import test from 'node:test';
import { Readable } from 'node:stream';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { EventEmitter } from 'node:events';
import { createHash } from 'node:crypto';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';
import Module, { createRequire } from 'node:module';
import { createConnectionStore, normalizeConnection } from '../src/account-config.js';
import { createSettingsHost, inspectQQSettingsFrame, isQQSettingsFrame } from '../src/settings-host.js';
import { TEST_GROUP } from '../src/qq-reception.js';
import { V2_DEFAULT } from '../src/social-v2.js';
import { DEFAULT_V2_TOOLING } from '../src/v2-tooling.js';
import { DEFAULT_MEMORY_POLICY } from '../src/memory-policy.js';
import { WHALE_PERSONA_ID } from '../src/builtin-personas.js';

const A = 'u_FixtureA_123456', B = 'u_FixtureB_654321';
const SECRET = 'SYNTHETIC_CHAT_KEY_NOT_REAL';
const SECRET_B = 'SYNTHETIC_OTHER_KEY_NOT_REAL';
const ENDPOINT = 'https://fixture.invalid/v1';
const MODEL = 'fixture-model';
const code = expected => e => e?.code === expected;
const sha = value => createHash('sha256').update(value).digest('hex');
const deferred = () => {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return { promise, resolve };
};

function fixture(t) {
  const tmp = fs.realpathSync(os.tmpdir());
  const root = fs.mkdtempSync(path.join(tmp, 'longhun-next-settings-'));
  const decrypts = [], encrypts = [];
  const box = prefix => Object.freeze({ tag: prefix });
  let available = true;
  // Memory-backed stand-in: bytes on disk are opaque test identifiers, never a real key.
  const table = new Map();
  const keyFor = (key, prefix) => {
    const id = prefix + '_' + (table.size + 1);
    table.set(id, key);
    return Buffer.from(id, 'utf8');
  };
  const safeStorage = {
    isEncryptionAvailable: () => available,
    decryptString(buf) {
      const id = buf.toString('utf8');
      decrypts.push(id);
      if (!table.has(id)) throw Error('synthetic decryption failure');
      return table.get(id);
    },
    encryptString(value) { encrypts.push(box('next')); return keyFor(value, 'NEXT'); }
  };
  const store = createConnectionStore({ dataRoot: root, safeStorage });
  const beforeCleanup = [];
  function old(uid, opts = {}) {
    const dir = path.join(root, 'gpt_reply', 'uid-profiles', sha(uid));
    fs.mkdirSync(dir, { recursive: true });
    const file = path.join(dir, 'control-settings.json');
    const settings = { version: 3, accountUid: uid, config: { accountUid: uid, baseUrl: ENDPOINT, model: MODEL,
      groupIds: ['SYNTHETIC_GROUP'], timeout: 90, enabled: true, systemPrompt: 'SYNTHETIC_PERSONA' },
    encryptedKey: keyFor(uid === A ? SECRET : SECRET_B, 'OLD').toString('base64'), ...opts };
    fs.writeFileSync(file, JSON.stringify(settings));
    return file;
  }
  function own(uid) { return path.join(root, 'longhun_next', 'uid-profiles', sha(uid), 'chat-connection.json'); }
  t.after(() => {
    for (const close of beforeCleanup) close(); // sqlite files are exclusively locked on Windows
    const absolute = path.resolve(root);
    if (path.dirname(absolute) !== tmp || !path.basename(absolute).startsWith('longhun-next-settings-')) throw Error('unsafe test cleanup');
    fs.rmSync(absolute, { recursive: true, force: true });
  });
  return { root, decrypts, encrypts, old, own, store, beforeCleanup, suspend: () => { available = false; } };
}

function view(url = 'app://./renderer/index.html#/setting') {
  const sender = new EventEmitter();
  sender.send = () => {};
  sender.isDestroyed = () => false;
  sender.mainFrame = { url };
  return { sender, senderFrame: sender.mainFrame };
}
function registry(f, fetchImpl = () => assert.fail('unexpected model request'), getWindows, nativeImage, searchResolve, publicRequest, other = {}) {
  return createSettingsHost({ connections: f.store, allowFrame: event => isQQSettingsFrame(event, '/qq/resources'),
    fetchImpl, getWindows, nativeImage, searchResolve, publicRequest, ...other });
}

test('matching UID import keeps the old record intact and copies only three fields; reading status decrypts nothing', t => {
  const f = fixture(t), prior = f.old(A), data = fs.readFileSync(prior);
  f.old(B);
  assert.deepEqual(f.store.status(A), { configured: false, encryptionAvailable: true });
  assert.equal(f.decrypts.length, 0);
  f.store.importLegacy(A);
  assert.ok(fs.readFileSync(prior).equals(data));
  assert.equal(f.decrypts.length, 1);
  assert.equal(f.encrypts.length, 1);
  const produced = fs.readFileSync(f.own(A), 'utf8');
  const parsed = JSON.parse(produced);
  assert.deepEqual(Object.keys(parsed).sort(), ['accountUid', 'encryptedKey', 'endpoint', 'modelId', 'version']);
  assert.equal(parsed.endpoint, ENDPOINT + '/chat/completions');
  assert.notEqual(parsed.encryptedKey, JSON.parse(data).encryptedKey);
  for (const s of [SECRET, SECRET_B, 'SYNTHETIC_GROUP', 'SYNTHETIC_PERSONA']) assert.ok(!produced.includes(s));
  assert.equal(f.store.status(B).configured, false);
  assert.equal(f.store.status(A).modelId, MODEL);
  assert.equal(f.decrypts.length, 1);
  assert.equal(f.store.forAgent(A).readKey(), SECRET);
  assert.throws(() => f.store.importLegacy(A), code('CONNECTION_ALREADY_CONFIGURED'));
  assert.equal(f.decrypts.length, 2);
});

test('fails closed on missing account, bad binding, bad ciphertext, unavailable encryption and unsafe files', t => {
  const f = fixture(t);
  f.old(B);
  assert.throws(() => f.store.importLegacy(A), code('LEGACY_CONNECTION_MISSING'));
  f.old(A, { accountUid: B });
  assert.throws(() => f.store.importLegacy(A), code('LEGACY_ACCOUNT_MISMATCH'));
  const file = f.old(A, { encryptedKey: 'bm90LWEtcmVhbC1zZWFs' });
  assert.throws(() => f.store.importLegacy(A), code('LEGACY_KEY_UNAVAILABLE'));
  f.old(A);
  const hard = path.join(path.dirname(file), 'hardlink.json');
  fs.linkSync(file, hard);
  assert.throws(() => f.store.importLegacy(A), code('CONNECTION_STORAGE_UNSAFE'));
  fs.unlinkSync(hard);
  f.suspend();
  assert.throws(() => f.store.importLegacy(A), code('CONNECTION_ENCRYPTION_UNAVAILABLE'));
  assert.ok(!fs.existsSync(f.own(A)) && !fs.existsSync(f.own(B)));
});

test('manual entries must provide a new key and cannot silently fall back across endpoints/accounts', t => {
  const f = fixture(t);
  f.old(A);
  f.store.importLegacy(A);
  assert.throws(() => f.store.saveManual(A, { endpoint: 'https://other.invalid', modelId: 'alt' }), code('CONNECTION_KEY_INVALID'));
  assert.equal(f.store.forAgent(A).endpoint, ENDPOINT + '/chat/completions');
  f.store.saveManual(A, { endpoint: 'https://other.invalid/v2/chat/completions/', modelId: ' new ', key: SECRET_B });
  assert.equal(f.store.forAgent(A).endpoint, 'https://other.invalid/v2/chat/completions');
  assert.equal(f.store.forAgent(A).readKey(), SECRET_B);
  assert.equal(f.store.status(A).modelId, 'new');
  assert.throws(() => f.store.forAgent(B), code('CONNECTION_NOT_CONFIGURED'));
  for (const bad of ['http://localhost:3100/v1', 'https://a:b@fixture.invalid', 'https://fixture.invalid/?key=secret']) {
    assert.throws(() => normalizeConnection(bad, MODEL), code('CONNECTION_ENDPOINT_INVALID'));
  }
});

test('settings gate rejects remote pages, non-settings routes and subframes', () => {
  const root = '/qq/resources';
  assert.ok(isQQSettingsFrame(view(), root));
  assert.ok(isQQSettingsFrame(view('app://./index.html#/setting'), root));
  for (const url of ['https://fixture.invalid/#/setting', 'app://evil/index.html#/setting', 'app://./index.html#/main',
    'app://./other.html#/setting', 'file:///unrelated/index.html#/setting']) assert.ok(!isQQSettingsFrame(view(url), root));
  const e = view();
  assert.ok(!isQQSettingsFrame({ sender: e.sender, senderFrame: { url: e.senderFrame.url } }, root));
});

test('accepts local Settings sub-routes and identical Electron frame identities, but not external origins or stale frames', () => {
  const root = path.resolve('fixture/resources');
  const location = pathToFileURL(path.join(root, 'app', 'application.asar', 'renderer', 'index.html'));
  location.search = '?loader=fixture';
  location.hash = '/setting/general?pane=plugin';
  assert.ok(isQQSettingsFrame(view(location.href), root));
  for (const local of ['app://./renderer/index.html?window=settings#/setting/general',
    'app://-/renderer/index.html#/setting?pane=plugins', 'app:///index.html#/setting']) {
    assert.ok(isQQSettingsFrame(view(local), root), local);
  }
  const e = view();
  e.sender.mainFrame.frameTreeNodeId = 27;
  assert.ok(isQQSettingsFrame({ sender: e.sender, senderFrame: { ...e.sender.mainFrame } }, root));
  assert.equal(inspectQQSettingsFrame({ sender: e.sender, senderFrame: { ...e.sender.mainFrame, frameTreeNodeId: 28 } }, root), 'SETTINGS_TOP_FRAME_REQUIRED');
  assert.equal(inspectQQSettingsFrame({ sender: e.sender, senderFrame: { ...e.sender.mainFrame, url: location.href } }, root), 'SETTINGS_TOP_FRAME_REQUIRED');
  assert.equal(inspectQQSettingsFrame(view('app://./index.html#/settings'), root), 'SETTINGS_ROUTE_MISMATCH');
  assert.equal(inspectQQSettingsFrame(view('app://./index.html#/main?x=#/setting'), root), 'SETTINGS_ROUTE_MISMATCH');
  assert.equal(inspectQQSettingsFrame(view('https://fixture.invalid/index.html#/setting?x=token'), root), 'SETTINGS_ORIGIN_MISMATCH');
  assert.equal(inspectQQSettingsFrame(view(location.href), path.resolve('somewhere-else')), 'SETTINGS_FILE_ENTRY_MISMATCH');
});

test('IPC requires current login ticket and explicit consent; import performs no model request', async t => {
  const f = fixture(t); f.old(A); f.old(B);
  const host = registry(f), event = view();
  t.after(host.close);
  assert.deepEqual(await host.invoke('status', event), { ok: true, ready: false });
  host.login(A);
  const a = await host.invoke('status', event);
  assert.ok(a.ready && a.ticket);
  assert.ok(!JSON.stringify(a).includes(A) && !JSON.stringify(a).includes(SECRET));
  assert.equal((await host.invoke('importLegacy', event, { ticket: a.ticket, confirm: false })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await host.invoke('importLegacy', event, { ticket: a.ticket, confirm: true, uid: B })).code, 'CONNECTION_CONFIRM_REQUIRED');
  host.login(B);
  assert.equal((await host.invoke('importLegacy', event, { ticket: a.ticket, confirm: true })).code, 'CONNECTION_SESSION_CHANGED');
  const b = await host.invoke('status', event);
  assert.equal((await host.invoke('importLegacy', view('https://fixture.invalid/#/setting'), { ticket: b.ticket, confirm: true })).code, 'SETTINGS_NOT_TRUSTED');
  const result = await host.invoke('importLegacy', event, { ticket: b.ticket, confirm: true });
  assert.ok(result.configured);
  assert.ok(!fs.existsSync(f.own(A)));
  assert.ok(fs.existsSync(f.own(B)));
  assert.ok(!JSON.stringify(result).includes(SECRET_B));
});

test('explicit isolated model test runs through real Pi with the local account config, no QQ fields or raw output', async t => {
  const f = fixture(t); f.old(A);
  const seen = [];
  const host = registry(f, async (url, request) => {
    seen.push({ url, request });
    return Response.json({ choices: [{ finish_reason: 'stop', message: { role: 'assistant', content: 'LONGHUN_NEXT_OK' } }] });
  });
  t.after(host.close);
  const event = view();
  host.login(A);
  const opt = { ticket: (await host.invoke('status', event)).ticket, confirm: true };
  assert.ok((await host.invoke('importLegacy', event, opt)).ok);
  assert.equal(seen.length, 0);
  assert.deepEqual(await host.invoke('testConnection', event, opt), { ok: true, matched: true });
  assert.equal(seen.length, 1);
  assert.equal(seen[0].url, ENDPOINT + '/chat/completions');
  assert.equal(seen[0].request.headers.Authorization, 'Bearer ' + SECRET);
  assert.equal(JSON.parse(seen[0].request.body).model, MODEL);
  assert.equal(JSON.parse(seen[0].request.body).max_tokens,128,'text connection check unchanged');
  for (const s of [SECRET, A, 'SYNTHETIC_GROUP']) assert.ok(!seen[0].request.body.includes(s));
});

test('account switch and Settings navigation cancel a running test, do not retry or return old results', async t => {
  for (const reason of ['switch', 'navigation']) {
    const f = fixture(t); f.old(A);
    let calls = 0, stopped;
    const entered = deferred();
    const host = registry(f, (_url, req) => {
      calls++; stopped = req.signal; entered.resolve();
      return new Promise(() => {});
    });
    t.after(host.close);
    const window = view();
    host.login(A);
    const opt = { ticket: (await host.invoke('status', window)).ticket, confirm: true };
    await host.invoke('importLegacy', window, opt);
    const test = host.invoke('testConnection', window, opt);
    await entered.promise;
    assert.equal((await host.invoke('testConnection', window, opt)).code, 'CONNECTION_BUSY');
    if (reason === 'switch') host.login(B);
    else window.sender.emit('did-navigate-in-page');
    assert.equal((await test).code, 'AGENT_CANCELLED');
    assert.ok(stopped.aborted);
    assert.equal(calls, 1);
  }
});

function receptionFixture(t, fetchImpl, nativeImage, searchResolve, publicRequest, extra) {
  const f = fixture(t), event = view(), frames = [];
  const makeWindow = id => {
    const w = view('app://./index.html#/main').sender;
    w.id = id;
    w.send = (...args) => frames.push([id, ...args]);
    return w;
  };
  const wc = makeWindow(14), other = makeWindow(19), original = wc.send;
  const host = registry(f, fetchImpl, () => [{ webContents: wc }, { webContents: other }], nativeImage, searchResolve, publicRequest,
    {qqMediaRoot:path.join(f.root,'Tencent Files'),...extra});
  f.beforeCleanup.push(host.close);
  host.login(A);
  let msgId = 0;
  const record = (text, senderUid = B, fields = {}) => ({ chatType: 2, peerUid: TEST_GROUP, senderUid,
    msgId: String(++msgId), msgTime: Math.floor(Date.now() / 1000), elements: [{ elementType: 1, textElement: { content: text } }], ...fields });
  const push = (name, payload, target = wc) => target.send('RM_IPCFROM_MAIN' + target.id, {},
    { cmdName: 'nodeIKernelMsgListener/' + name, payload });
  const recv = (r, target) => push('onRecvActiveMsg', { msgList: [r] }, target);
  const echo = (r, target) => push('onAddSendMsg', { msgRecord: r }, target);
  const status = () => host.invoke('status', event);
  async function arm() {
    const options = { ticket: (await status()).ticket, confirm: true };
    const result = await host.invoke('startReception', event, options);
    assert.equal(result.workbench.phase, 'calibrating');
    return { options, calibration: result.workbench.calibration };
  }
  return { f, wc, other, original, host, status, event, frames, record, echo, recv, arm, push };
}

test('V2 settings persist only for the active UID and refuse stale tickets and malformed policies', async t => {
  const f = fixture(t), host = registry(f), event = view();
  t.after(host.close);
  host.login(A);
  const a = await host.invoke('status', event);
  const policy = { ...V2_DEFAULT, unaddressed: 'listen' };
  const args = { ticket: a.ticket, confirm: true, policy };
  assert.deepEqual(a.socialV2, V2_DEFAULT);
  assert.equal((await host.invoke('saveSocialV2', event, { ...args, policy: { ...policy, enabled: false } })).code, 'V2_POLICY_INVALID');
  assert.equal((await host.invoke('saveSocialV2', event, { ...args, confirm: false })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.deepEqual((await host.invoke('saveSocialV2', event, args)).socialV2, policy);
  assert.deepEqual(f.store.readV2(A), policy);
  assert.ok(!fs.existsSync(f.own(A)));
  assert.equal(f.decrypts.length, 0);
  host.login(B);
  assert.equal((await host.invoke('saveSocialV2', event, args)).code, 'CONNECTION_SESSION_CHANGED');
  assert.deepEqual((await host.invoke('status', event)).socialV2, V2_DEFAULT);
});

test('saving just the three web switches preserves the active profile and rejects unauthorized or inconsistent changes', async t => {
  const f = fixture(t), host = registry(f), event = view();
  t.after(host.close);
  const previous = { ...DEFAULT_V2_TOOLING, wakeMode: 'rules', keywords: ['测试'], maxWaitSeconds: 7,
    tools: { ...DEFAULT_V2_TOOLING.tools, getImages: true, reportFeedback: true } };
  f.store.saveV2Tooling(A, previous);
  host.login(A);
  const { ticket } = await host.invoke('status', event);
  const web = { webSearch: false, webFetch: false, webReadLink: true };
  const save = { ticket, confirm: true, web };
  const attempt = (input, from = event) => host.invoke('saveV2Tooling', from, input);
  assert.equal((await attempt(save, view('https://fixture.invalid/#/setting'))).code, 'SETTINGS_NOT_TRUSTED');
  assert.equal((await attempt({ ticket, web })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await attempt({ ...save, config: previous })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await attempt({ ...save, web: { ...web, getImages: false } })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await attempt({ ...save, web: { webReadLink: true } })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await attempt({ ...save, web: { ...web, webReadLink: 'true' } })).code, 'V2_TOOLING_INVALID');
  assert.equal((await attempt({ ...save, web: { ...web, webFetch: true } })).code, 'V2_TOOLING_INVALID');
  assert.deepEqual(f.store.readV2Tooling(A), previous);

  const accepted = await attempt(save);
  const expected = { ...previous, tools: { ...previous.tools, ...web } };
  assert.equal(accepted.ok, true);
  assert.deepEqual(accepted.v2Tooling, expected);
  assert.deepEqual(f.store.readV2Tooling(A), expected);
  assert.deepEqual(f.store.readV2Tooling(B), DEFAULT_V2_TOOLING);
  assert.equal(f.decrypts.length, 0);
  host.login(B);
  assert.equal((await attempt(save)).code, 'CONNECTION_SESSION_CHANGED');
  assert.deepEqual(f.store.readV2Tooling(B), DEFAULT_V2_TOOLING);
});

test('one opt-in plain message reaches real Pi once; invalid group, window, age, self and media are left alone', async t => {
  const seen = [];
  const x = receptionFixture(t, async (url, request) => {
    seen.push({ url, request });
    return Response.json({ choices: [{ finish_reason: 'stop', message: { role: 'assistant',
      content: JSON.stringify({ action: 'reply', text: '草稿 ' + SECRET }) } }] });
  });
  const { f, host, event, status, record, echo, recv, wc, other, frames, original } = x;
  f.store.saveManual(A, { endpoint: ENDPOINT, modelId: MODEL, key: SECRET });
  recv(record('未开始'));
  assert.equal((await status()).workbench.phase, 'idle');
  const { options, calibration } = await x.arm();
  echo(record(calibration));
  assert.equal((await status()).workbench.phase, 'calibrating');
  echo(record(calibration, A));
  const { workbench: { prefix } } = await status();
  const tokenText = prefix + ' 呼叫 如何折纸？';
  recv(record(tokenText), other);
  recv(record(tokenText, B, { peerUid: '111222333' }));
  recv(record(tokenText, B, { peerUin: '111222333' }));
  recv(record(tokenText, B, { msgTime: Math.floor(Date.now() / 1000) - 5 }));
  recv(record(tokenText, A));
  recv(record(tokenText, B, { elements: [{ elementType: 1, textElement: { content: tokenText }, picElement: {} }] }));
  recv(record('没有口令'));
  assert.equal((await status()).workbench.phase, 'waiting');
  recv(record(tokenText));
  assert.equal(wc.send, original);
  assert.deepEqual(Object.fromEntries(Object.entries((await status()).workbench).filter(([k]) => ['phase', 'text', 'directed'].includes(k))),
    { phase: 'captured', text: '如何折纸？', directed: true });
  assert.equal((await host.invoke('status', view())).workbench.phase, 'idle');
  assert.equal(seen.length, 0);
  const reviewId = (await status()).workbench.reviewId;
  assert.equal((await host.invoke('draftReception', event, { ...options, reviewId: 'stale', allowModel: true })).code, 'RECEPTION_REVIEW_CHANGED');
  assert.equal((await host.invoke('draftReception', event, { ...options, reviewId, allowModel: false })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await host.invoke('draftReception', event, { ...options, reviewId, confirm: false, allowModel: true })).code, 'CONNECTION_CONFIRM_REQUIRED');
  const framesBefore = frames.length;
  const draft = await host.invoke('draftReception', event, { ...options, reviewId, allowModel: true });
  assert.equal(draft.workbench.phase, 'draft_ready');
  assert.equal(draft.workbench.draft, '草稿 [已隐藏连接密钥]');
  assert.equal(frames.length, framesBefore);
  assert.equal(seen.length, 1);
  assert.equal(seen[0].url, ENDPOINT + '/chat/completions');
  assert.equal(seen[0].request.headers.Authorization, 'Bearer ' + SECRET);
  const { messages, tools } = JSON.parse(seen[0].request.body);
  assert.equal(tools, undefined);
  assert.equal(messages.length, 2);
  assert.match(messages[0].content, /模拟明确呼叫/);
  assert.equal(messages[1].content, '如何折纸？');
  for (const string of [SECRET, A, B, TEST_GROUP, calibration, prefix]) assert.ok(!seen[0].request.body.includes(string));
  assert.equal((await host.invoke('draftReception', event, { ...options, reviewId, allowModel: true })).code, 'RECEPTION_NOT_READY');
  assert.equal((await host.invoke('stopReception', event, options)).workbench.phase, 'idle');
});

test('local listening does not need a configured model; Pi can also choose to ignore', async t => {
  let requests = 0;
  const x = receptionFixture(t, async () => {
    requests++;
    return Response.json({ choices: [{ finish_reason: 'stop', message: { role: 'assistant', content: '{"action":"ignore"}' } }] });
  });
  const { f, host, event, status, record, echo, recv } = x;
  for (const unaddressed of ['listen', 'agent']) {
    if (unaddressed === 'agent') f.store.saveManual(A, { endpoint: ENDPOINT, modelId: MODEL, key: SECRET });
    const { options, calibration } = await x.arm();
    await host.invoke('saveSocialV2', event, { ...options, policy: { ...V2_DEFAULT, unaddressed } });
    echo(record(calibration, A));
    recv(record((await status()).workbench.prefix + ' 今天天气不错'));
    const result = await host.invoke('draftReception', event, { ...options, reviewId: (await status()).workbench.reviewId,
      allowModel: unaddressed === 'agent' });
    assert.equal(result.workbench.phase, 'ignored');
    assert.equal(Object.hasOwn(result.workbench, 'draft'), false);
    assert.equal(requests, unaddressed === 'agent' ? 1 : 0);
    await host.invoke('stopReception', event, options);
  }
});

test('switch and stop cancel a V2 request and hide a late provider response', async t => {
  for (const reason of ['switch', 'stop']) {
    const entered = deferred(), release = deferred();
    let signal, requests = 0;
    const x = receptionFixture(t, (_url, req) => { requests++; signal = req.signal; entered.resolve(); return release.promise; });
    const { f, host, event, status, record, echo, recv } = x;
    f.store.saveManual(A, { endpoint: ENDPOINT, modelId: MODEL, key: SECRET });
    const { options, calibration } = await x.arm();
    echo(record(calibration, A));
    recv(record((await status()).workbench.prefix + ' 测试'));
    const pending = host.invoke('draftReception', event, { ...options, reviewId: (await status()).workbench.reviewId, allowModel: true });
    await entered.promise;
    const change = await host.invoke('saveSocialV2', event, { ...options, policy: V2_DEFAULT });
    assert.equal(change.code, 'CONNECTION_BUSY');
    if (reason === 'stop') await host.invoke('stopReception', event, options);
    else host.login(B);
    assert.equal((await pending).code, 'AGENT_CANCELLED');
    assert.equal(signal.aborted, true);
    release.resolve(Response.json({ choices: [{ finish_reason: 'stop', message: { role: 'assistant', content: '{"action":"reply","text":"late"}' } }] }));
    assert.equal((await status()).workbench.phase, 'idle');
    assert.equal(requests, 1);
  }
});

test('group policy is authoritative, block wins, empty allow denies and revocation cancels a running approval', async t => {
  const entered = deferred();
  let signal, calls = 0;
  const x = receptionFixture(t, (_url, req) => { calls++; signal = req.signal; entered.resolve(); return new Promise(() => {}); });
  const { f, host, event, status, record, echo, recv } = x;
  f.store.saveManual(A, { endpoint: ENDPOINT, modelId: MODEL, key: SECRET });
  const base = { ticket: (await status()).ticket, confirm: true }, groupId = '12345678';
  const start = () => host.invoke('startReception', event, { ...base, groupId });
  assert.equal((await start()).code, 'ACCESS_GROUP_DENIED');
  assert.ok((await host.invoke('saveAccess', event, { ...base, config: { allowGroups: [groupId], denyGroups: [groupId] } })).ok);
  assert.equal((await start()).code, 'ACCESS_GROUP_DENIED');
  assert.equal((await host.invoke('saveAccess', event, { ...base, config: { allowGroups: [1], denyGroups: [] } })).code, 'ACCESS_INVALID');
  assert.ok((await host.invoke('saveAccess', event, { ...base, config: { allowGroups: [groupId], denyGroups: [] } })).ok);
  const { workbench: { calibration } } = await start();
  echo(record(calibration, A, { peerUid: groupId }));
  const cue = (await status()).workbench.prefix + ' 测试';
  recv(record(cue));
  assert.equal((await status()).workbench.phase, 'waiting');
  recv(record(cue, B, { peerUid: groupId }));
  const { reviewId } = (await status()).workbench;
  assert.ok(reviewId);
  const pending = host.invoke('draftReception', event, { ...base, reviewId, allowModel: true });
  await entered.promise;
  const saved = await host.invoke('saveAccess', event, { ...base, config: { allowGroups: [], denyGroups: [] } });
  assert.equal(saved.workbench.phase, 'idle');
  assert.equal((await pending).code, 'AGENT_CANCELLED');
  assert.equal(signal.aborted, true);
  assert.equal((await start()).code, 'ACCESS_GROUP_DENIED');
  assert.equal(calls, 1);
  host.login(B);
  assert.deepEqual((await status()).access.allowGroups, [TEST_GROUP]);
});

test('role changes invalidate outstanding approval; only the active UID role is injected with a character limit', async t => {
  let request;
  const x = receptionFixture(t, async (_url, req) => {
    request = JSON.parse(req.body);
    return Response.json({ choices: [{ finish_reason: 'stop', message: { role: 'assistant', content: '{"action":"reply","text":"好的"}' } }] });
  });
  const { f, host, event, status, record, echo, recv } = x;
  f.store.saveManual(A, { endpoint: ENDPOINT, modelId: MODEL, key: SECRET });
  const role = { active: '龙魂', maxInjectChars: 5600,
    roles: [{ name: '龙魂', content: 'A'.repeat(5600) + 'OMIT_END' }, { name: '库中未启用', content: 'OMIT_INACTIVE' }] };
  f.store.saveRoles(B, { active: '其他', maxInjectChars: 1000, roles: [{ name: '其他', content: 'OMIT_OTHER_UID' }] });
  async function capture() {
    const { options, calibration } = await x.arm();
    echo(record(calibration, A));
    recv(record((await status()).workbench.prefix + ' 呼叫 你好'));
    return { ...options, reviewId: (await status()).workbench.reviewId };
  }
  const first = await capture();
  assert.equal((await host.invoke('saveRoles', event, { ticket: first.ticket, confirm: true, config: role })).workbench.phase, 'idle');
  const second = await capture();
  assert.equal((await host.invoke('draftReception', event, { ...first, allowModel: true })).code, 'RECEPTION_REVIEW_CHANGED');
  assert.equal(request, undefined);
  assert.equal((await host.invoke('draftReception', event, { ...second, allowModel: true })).workbench.phase, 'draft_ready');
  assert.match(request.messages[0].content, /A{5600}$/);
  assert.doesNotMatch(request.messages[0].content, /OMIT_/);
  assert.equal(request.messages[1].content, '你好');
  host.login(B);
  assert.equal((await status()).personas.active, '其他');
});

test('choosing the bundled persona persists only its ID for this login and supplies compatible style on the next approved Pi draft', async t => {
  const requests = [];
  const x = receptionFixture(t, async (_url, request) => {
    requests.push(JSON.parse(request.body));
    return textReply('{"action":"reply","text":"才不胖"}');
  });
  const before = await x.status();
  assert.equal(before.personas.active, null);
  assert.equal(before.builtInPersonas[0].id, WHALE_PERSONA_ID);
  const setting = await x.host.invoke('saveRoles', x.event, { ticket: before.ticket, confirm: true,
    config: { ...before.personas, active: WHALE_PERSONA_ID } });
  assert.equal(setting.personas.active, WHALE_PERSONA_ID);
  assert.deepEqual(setting.personas.roles, []);
  assert.equal(requests.length, 0);
  const round = await openToolRound(x, {}, ' 呼叫 你是谁');
  const reply = await round.approve();
  assert.equal(reply.workbench?.draft, '才不胖', JSON.stringify(reply));
  assert.match(requests[0].messages[0].content, /蓝色大肥鱼/);
  assert.doesNotMatch(requests[0].messages[0].content, /mcp__web-search-safe__/);
  x.host.login(B);
  assert.equal((await x.status()).personas.active, null);
});

const toolReply = (name, args, id = 'call_fixture') => Response.json({ choices: [{ finish_reason: 'tool_calls',
  message: { role: 'assistant', content: null, tool_calls: [{ id, type: 'function', function: { name, arguments: JSON.stringify(args) } }] } }] });
const textReply = content => Response.json({ choices: [{ finish_reason: 'stop', message: { role: 'assistant', content } }] });

async function openToolRound(x, patch = {}, message = ' 呼叫 测试', nativeMention = false) {
  const { f, host, status, event, echo, recv, record } = x;
  f.store.saveManual(A, { endpoint: ENDPOINT, modelId: MODEL, key: SECRET });
  const config = { ...DEFAULT_V2_TOOLING, ...patch, tools: { ...DEFAULT_V2_TOOLING.tools, ...patch.tools } };
  const auth = { ticket: (await status()).ticket, confirm: true };
  assert.equal((await host.invoke('saveV2Tooling', event, { ...auth, config })).ok, true);
  const { options, calibration } = await x.arm();
  echo(record(calibration, A));
  const word = (await status()).workbench.prefix + message;
  recv(nativeMention ? record('', B, { elements: [
    { elementType: 1, textElement: { atType: 2, atNtUid: A, content: '@bot' } },
    { elementType: 1, textElement: { content: ' ' + word } }
  ] }) : record(word));
  const { workbench } = await status();
  return { workbench, options, approve: () => host.invoke('draftReception', event, { ...options, reviewId: workbench.reviewId, allowModel: true }) };
}

test('wake-only mode blocks unrelated messages and accepts a structured QQ self-mention with test cue', async t => {
  const x = receptionFixture(t);
  const cfg = { wakeMode: 'rules', keywords: ['龙魂'], tools: { socialState: true } };
  const missed = await openToolRound(x, cfg, ' 今天测试');
  assert.equal(missed.workbench.phase, 'wake_skipped');
  assert.equal((await missed.approve()).code, 'RECEPTION_NOT_READY');
  await x.host.invoke('stopReception', x.event, missed.options);
  const at = await openToolRound(x, cfg, ' 你好', true);
  assert.equal(at.workbench.phase, 'captured');
  assert.equal(at.workbench.wakeReason, 'mention');
  assert.equal(at.workbench.text, '你好');
});

test('configured Pi preview tool runs once, returns a receipt and never generates QQ transport calls', async t => {
  const requests = [];
  const x = receptionFixture(t, async (_url, req) => {
    requests.push(JSON.parse(req.body));
    return requests.length === 1 ? toolReply('qq_preview_send', { parts: ['你好', '再见 ' + SECRET] }) : textReply('{"action":"preview"}');
  });
  const round = await openToolRound(x, { previewGapMs: 1400, tools: { previewMessage: true } });
  const frames = x.frames.length;
  const result = await round.approve();
  assert.equal(result.workbench?.phase, 'preview_ready', JSON.stringify(result));
  assert.deepEqual(result.workbench.previewParts, [{ text: '你好', delayMs: 0 }, { text: '再见 [已隐藏连接密钥]', delayMs: 1400 }]);
  assert.deepEqual(result.workbench.toolActivity, { tool: 'qq_preview_send', status: 'preview_ready' });
  assert.equal(x.frames.length, frames);
  assert.equal(requests.length, 2);
  assert.deepEqual(requests[0].tools.map(t => t.function.name), ['qq_preview_send']);
  assert.ok(!Object.hasOwn(requests[1], 'tools'));
  const [{ tool_calls: [call] }, receipt] = requests[1].messages.slice(-2);
  assert.equal(receipt.tool_call_id, call.id);
  assert.deepEqual(JSON.parse(receipt.content), { status: 'preview_ready', parts: 2, gapMs: 1400, sent: false });
});

test('wait hands one same-sender follow-up to Pi, rejects other inputs, and detaches afterward', async t => {
  const requests = [], first = deferred();
  const x = receptionFixture(t, async (_url, req) => {
    requests.push(JSON.parse(req.body));
    if (requests.length === 1) { first.resolve(); return toolReply('qq_wait_for_messages', { seconds: 1 }); }
    return textReply('{"action":"reply","text":"收到续句"}');
  });
  const round = await openToolRound(x, { tools: { waitMessages: true } });
  assert.ok(round.workbench.followupCue);
  const pending = round.approve();
  await first.promise;
  for (let i = 0; x.wc.send === x.original && i < 20; i++) await new Promise(resolve => setImmediate(resolve));
  assert.notEqual(x.wc.send, x.original);
  const cue = round.workbench.followupCue;
  x.recv(x.record(cue + ' 别人的文字', 'u_FixtureC_987654'));
  x.recv(x.record(cue + ' 错群', B, { peerUid: '12345678' }));
  x.recv(x.record(cue + ' 错窗口'), x.other);
  x.recv(x.record(cue + ' 正确续句'));
  const result = await pending;
  assert.equal(result.workbench?.phase, 'draft_ready', JSON.stringify(result));
  assert.deepEqual(JSON.parse(requests[1].messages.at(-1).content), { status: 'message_arrived', text: '正确续句' });
  assert.doesNotMatch(JSON.stringify(requests), new RegExp(cue));
  assert.equal(x.wc.send, x.original);
});

test('off-list, malformed, and second tool attempts fail without the forbidden action or extra request', async t => {
  for (const kind of ['off-list', 'malformed', 'second-call']) {
    let requests = 0;
    const x = receptionFixture(t, async () => {
      requests++;
      if (kind === 'off-list') return toolReply('qq_preview_send', { parts: ['disallowed'] });
      if (kind === 'malformed') return toolReply('qq_social_state', { groupId: '12345678' });
      return toolReply('qq_social_state', {});
    });
    const round = await openToolRound(x, { tools: { socialState: true } });
    assert.equal((await round.approve()).code, kind === 'malformed' ? 'PI_TOOL_ARGUMENTS_INVALID' : 'PI_TOOL_NOT_ALLOWED');
    assert.equal(requests, kind === 'second-call' ? 2 : 1);
    const { workbench } = await x.status();
    assert.equal(workbench.phase, 'draft_failed');
    assert.equal(workbench.previewParts, undefined);
  }
});

test('an unanswered wait times out once and disabling it cancels an active wait without another request', async t => {
  for (const revoke of [false, true]) {
    const first = deferred(), requests = [];
    const x = receptionFixture(t, async (_url, req) => {
      requests.push(JSON.parse(req.body));
      if (requests.length === 1) { first.resolve(); return toolReply('qq_wait_for_messages', { seconds: 1 }); }
      return textReply('{"action":"reply","text":"没等到续句"}');
    });
    const round = await openToolRound(x, { tools: { waitMessages: true } });
    const pending = round.approve();
    await first.promise;
    if (revoke) {
      for (let i = 0; x.wc.send === x.original && i < 20; i++) await new Promise(resolve => setImmediate(resolve));
      assert.notEqual(x.wc.send, x.original);
      const result = await x.host.invoke('saveV2Tooling', x.event, { ...round.options, config: DEFAULT_V2_TOOLING });
      assert.equal(result.workbench.phase, 'idle');
      assert.equal((await pending).code, 'AGENT_CANCELLED');
      assert.equal(requests.length, 1);
    } else {
      const result = await pending;
      assert.equal(result.workbench?.phase, 'draft_ready', JSON.stringify(result));
      assert.deepEqual(result.workbench.toolActivity, { tool: 'qq_wait_for_messages', status: 'timeout' });
      assert.deepEqual(JSON.parse(requests[1].messages.at(-1).content), { status: 'timeout' });
      assert.equal(requests.length, 2);
    }
    assert.equal(x.wc.send, x.original);
  }
});

function assertProviderVisionBudget(body) {
  assert.ok(body.messages.some(m => Array.isArray(m.content) && m.content.some(p => p.type === 'image_url')));
  for (const field of ['max_tokens','max_completion_tokens','max_output_tokens']) {
    assert.equal(Object.hasOwn(body,field),false,field+' must be absent from the serialized vision request');
  }
}

test('the approved local image is sent only after Pi calls the image tool, as one multimodal continuation', async t => {
  const calls = [], photo = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAAXNSR0IArs4c6QAAAARnQU1BAACxjwv8YQUAAAAJcEhZcwAADsMAAA7DAcdvqGQAAAATSURBVBhXY2Bg+P+fAQ4aGP4DAB90A377lKv2AAAAAElFTkSuQmCC', 'base64');
  const redrawn = Buffer.from('ffd8ffc00011080002000203011100021100031100ffd9', 'hex');
  const x = receptionFixture(t, async (_url, req) => {
    calls.push(JSON.parse(req.body));
    return calls.length === 1 ? toolReply('qq_get_message_images', {}) : textReply('{"action":"reply","text":"这是测试图"}');
  }, { createFromBuffer: () => ({ isEmpty: () => false, getSize: () => ({ width: 2, height: 2 }), toBitmap: () => Buffer.alloc(16) }),
    createFromBitmap: () => ({ toJPEG: () => redrawn }) });
  const round = await openToolRound(x, { tools: { getImages: true } });
  const args = { ...round.options, reviewId: round.workbench.reviewId, bytes: new Uint8Array(photo) };
  assert.equal((await x.host.invoke('stageWorkbenchImage', view(), args)).code, 'RECEPTION_NOT_READY');
  const staged = await x.host.invoke('stageWorkbenchImage', x.event, args);
  assert.equal(staged.workbench?.image?.width, 2, JSON.stringify(staged));
  assert.equal(calls.length, 0);
  assert.equal((await round.approve()).code, 'RECEPTION_REVIEW_CHANGED');
  const result = await x.host.invoke('draftReception', x.event, { ...round.options, reviewId: staged.workbench.reviewId, allowModel: true });
  assert.equal(result.workbench?.phase, 'draft_ready', JSON.stringify(result));
  assert.equal(result.workbench.toolActivity.tool, 'qq_get_message_images');
  assert.equal(result.workbench.image, undefined);
  assert.equal(calls.length, 2);
  assert.doesNotMatch(JSON.stringify(calls[0]), /data:image/);
  assert.equal(calls[1].messages.at(-1).role, 'user');
  assert.equal(calls[1].messages.at(-1).content[1].image_url.url, staged.workbench.image.dataUrl);
  assert.equal(calls[0].max_tokens,384);
  assertProviderVisionBudget(calls[1]);
  assert.doesNotMatch(JSON.stringify(calls[1]), /iVBORw/);
});

test('only the selected QQ voice update is accepted and only Pi voice-text tool reveals the caption', async t => {
  const calls = [];
  const x = receptionFixture(t, async (_url, req) => {
    calls.push(JSON.parse(req.body));
    return calls.length === 1 ? toolReply('qq_get_voice_text', {}) : textReply('{"action":"reply","text":"已理解这条转写"}');
  });
  const round = await openToolRound(x, { tools: { getVoiceText: true } });
  const begin = await x.host.invoke('observeWorkbenchVoice', x.event, { ...round.options, reviewId: round.workbench.reviewId });
  assert.equal(begin.workbench.voiceStatus, 'waiting_audio');
  assert.equal((await x.host.invoke('draftReception', x.event, { ...round.options, reviewId: begin.workbench.reviewId, allowModel: true })).code,
    'VOICE_OBSERVATION_ACTIVE');
  const voice = (kind, sender, group, text) => x.record('', sender, { chatType: kind, peerUid: group,
    elements: [{ elementType: 4, pttElement: { text, filePath: 'DO_NOT_ACCESS_AUDIO' } }] });
  x.recv(voice(2, 'u_fixture_other', TEST_GROUP));
  x.recv(voice(2, B, '12345678'));
  assert.equal((await x.status()).workbench.voiceStatus, 'waiting_audio');
  const selected = voice(2, B, TEST_GROUP);
  x.recv(selected);
  assert.equal((await x.status()).workbench.voiceStatus, 'waiting_transcript');
  const final = { ...selected, elements: [{ elementType: 4, pttElement: { text: '这是已验证的语音测试句', filePath: 'DO_NOT_ACCESS_AUDIO' } }] };
  x.push('onActiveMsgInfoUpdate', { records: [{ ...final, msgId: '999999' }] });
  x.push('onActiveMsgInfoUpdate', { records: [{ ...final, peerUid: '12345678' }] });
  x.push('onActiveMsgInfoUpdate', { records: [final] }, x.other);
  assert.equal((await x.status()).workbench.transcript, undefined);
  x.push('onActiveMsgInfoUpdate', { records: [final] });
  const captured = (await x.status()).workbench;
  assert.equal(captured.transcript, '这是已验证的语音测试句');
  assert.equal(x.wc.send, x.original);
  assert.equal(calls.length, 0);
  const result = await x.host.invoke('draftReception', x.event, { ...round.options, reviewId: captured.reviewId, allowModel: true });
  assert.equal(result.workbench?.phase, 'draft_ready', JSON.stringify(result));
  assert.equal(result.workbench.toolActivity.tool, 'qq_get_voice_text');
  assert.equal(result.workbench.transcript, undefined);
  assert.equal(calls.length, 2);
  assert.doesNotMatch(JSON.stringify(calls[0]), /这是已验证/);
  assert.deepEqual(JSON.parse(calls[1].messages.at(-1).content), { status: 'transcript_ready', source: 'qq_native_manual', text: captured.transcript });
  assert.doesNotMatch(JSON.stringify(calls), /DO_NOT_ACCESS_AUDIO/);
});

test('prompt summary, message detail and feedback are actual scoped tools without QQ side effects', async t => {
  for (const [flag, name, args, receipt] of [
    ['getPrompt', 'qq_get_prompt', {}, 'observed'], ['getMessageDetail', 'qq_get_message_detail', {}, 'observed'],
    ['reportFeedback', 'qq_report_feedback', { text: '工作台测试反馈' }, 'feedback_recorded']
  ]) {
    const calls = [];
    const x = receptionFixture(t, async (_url, req) => {
      calls.push(JSON.parse(req.body));
      return calls.length === 1 ? toolReply(name, args) : textReply('{"action":"reply","text":"完成"}');
    });
    const round = await openToolRound(x, { tools: { [flag]: true } });
    const before = x.frames.length;
    const result = await round.approve();
    assert.equal(result.workbench?.phase, 'draft_ready', JSON.stringify(result));
    assert.deepEqual(calls[0].tools.map(t => t.function.name), [name]);
    assert.equal(JSON.parse(calls[1].messages.at(-1).content).status, receipt);
    assert.deepEqual(result.workbench.toolActivity, { tool: name, status: receipt });
    if (flag === 'reportFeedback') assert.equal(result.workbench.feedback, args.text);
    assert.equal(x.frames.length, before);
  }
});

test('memory is opt-in, agents only propose durable changes, and the next approved round receives only confirmed same-sender facts', async t => {
  let halt; t.after(() => halt?.());
  let mode = 'off'; const wires = [];
  const x = receptionFixture(t, async (_url, req) => {
    const body = JSON.parse(req.body); wires.push(body);
    if (mode === 'propose' && body.tools?.some(t => t.function.name === 'qq_memory_append')) {
      return toolReply('qq_memory_append', { key: '颜色偏好', value: '蓝色-专用测试事实' });
    }
    return textReply('{"action":"reply","text":"本轮测试完成"}');
  });
  halt = x.host.close;
  const toolFlags = { memoryAppend: true, memoryQuery: true };
  const off = await openToolRound(x, { tools: toolFlags }, ' 呼叫 无记忆');
  const first = await off.approve(); assert.equal(first.workbench?.phase, 'draft_ready', JSON.stringify(first));
  assert.equal(wires.length, 1); assert.equal(wires[0].tools, undefined);
  assert.equal(fs.existsSync(x.f.store.memoryLocation(A)), false);
  const args = { ticket: off.options.ticket, confirm: true };
  assert.equal((await x.host.invoke('saveMemoryPolicy', x.event, { ...args, policy: { ...DEFAULT_MEMORY_POLICY, enabled: true } })).ok, true);
  x.f.store.saveV2(A, { ...V2_DEFAULT, minIntervalSeconds: 0 });
  mode = 'propose';
  const configured = await openToolRound(x, { tools: toolFlags }, ' 呼叫 记住我的颜色偏好');
  const candidate = await configured.approve();
  assert.equal(candidate.workbench?.phase, 'draft_ready', JSON.stringify(candidate));
  assert.equal(candidate.workbench.memoryReport.pending, true);
  assert.equal(JSON.parse(wires.at(-1).messages.at(-1).content).approved, false);
  const ownerList = await x.host.invoke('viewMemory', x.event, { ticket: args.ticket, scopeId: null });
  assert.equal(ownerList.view.scopes.length, 1);
  const id = ownerList.view.scopes[0].id;
  const selected = (await x.host.invoke('viewMemory', x.event, { ticket: args.ticket, scopeId: id })).view.selected;
  assert.deepEqual(selected.facts, []);
  assert.equal(selected.pending[0].value, '蓝色-专用测试事实');
  assert.equal((await x.host.invoke('reviewMemory', x.event, { ...args, confirm: false, scopeId: id, candidateId: selected.pending[0].id, decision: 'approve' })).code,
    'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await x.host.invoke('reviewMemory', x.event, { ...args, scopeId: id, candidateId: selected.pending[0].id, decision: 'approve' })).ok, true);
  mode = 'recall';
  const recall = await openToolRound(x, { tools: toolFlags }, ' 呼叫 我的颜色偏好');
  const last = await recall.approve();
  assert.equal(last.workbench?.phase, 'draft_ready', JSON.stringify(last));
  assert.match(wires.at(-1).messages.find(m => m.content.includes('记忆资料')).content, /蓝色-专用测试事实/);
  assert.equal(last.workbench.memoryReport.archived, true);
  x.host.login(B);
  const newOwner = await x.status();
  assert.equal((await x.host.invoke('viewMemory', x.event, { ticket: args.ticket, scopeId: id })).code, 'CONNECTION_SESSION_CHANGED');
  assert.equal((await x.host.invoke('viewMemory', x.event, { ticket: newOwner.ticket, scopeId: id })).code, 'MEMORY_SCOPE_DENIED');
});

test('live Pi completes independent search, direct page and audited metadata without old search credentials', async t => {
  const modelRequests = [], providerRequests = [];
  const index = 'https://search.example.org/search', article = 'https://public.example.com/article';
  const x = receptionFixture(t, async (url, request) => {
    assert.equal(url, ENDPOINT + '/chat/completions');
    const body = JSON.parse(request.body);
    modelRequests.push(body);
    assert.equal(request.headers.Authorization, 'Bearer ' + SECRET);
    if (modelRequests.length === 1) return toolReply('web_search', { query: '开源 项目 动态' }, 'first_fixture');
    if (modelRequests.length === 2) {
      const hit = JSON.parse(body.messages.at(-1).content).results[0];
      assert.match(hit.id, /^web_[a-f0-9]{32}$/);
      assert.equal(hit.summary, '已发布试运行文档。');
      return toolReply('web_fetch', { result_id: hit.id }, 'second_fixture');
    }
    assert.equal(JSON.parse(body.messages.at(-1).content).status, 'read');
    return textReply('{"action":"reply","text":"这个项目已发布试运行文档。"}');
  }, undefined, async () => [{ address: '93.184.216.34', family: 4 }], async (url, _ip, _signal, form) => {
    providerRequests.push({ url: url.href, form });
    if (url.href === index) return publicFixture('application/json', JSON.stringify({ results: [{ title: '开源项目', url: article, content: '已发布试运行文档。' }] }));
    assert.equal(url.href, article);
    return publicFixture('text/html', '<title>开源项目</title><article>公告：已发布试运行文档。这是仓库提供的模拟公开正文，仅用于测试搜索后直接读取网页能否正常返回摘录。</article>');
  });
  const ticket = (await x.status()).ticket;
  const former = path.join(path.dirname(x.f.own(A)), 'deepseek-search.json');
  fs.mkdirSync(path.dirname(former), { recursive: true });
  fs.writeFileSync(former, 'synthetic obsolete bytes that must not even be parsed');
  assert.deepEqual((await x.status()).search, { configured: false, endpoint: '' });
  assert.equal((await x.host.invoke('saveSearch', x.event, { ticket, confirm: true, key: 'SYNTHETIC_OLD_SEARCH_VALUE' })).ok, false);
  const saved = await x.host.invoke('saveSearchIndex', x.event, { ticket, confirm: true, endpoint: 'https://search.example.org' });
  assert.equal(saved.search.configured, true);
  assert.equal(saved.search.endpoint, index);
  assert.equal(x.f.encrypts.length, 0);
  assert.doesNotMatch(JSON.stringify(saved), /SYNTHETIC/);
  assert.equal(modelRequests.length + providerRequests.length, 0);
  const round = await openToolRound(x, { tools: { webSearch: true, webFetch: true } }, ' 呼叫 查询开源项目动态');
  const result = await round.approve();
  assert.equal(result.workbench?.phase, 'draft_ready', JSON.stringify(result));
  assert.deepEqual(result.workbench.toolTrail, [{ tool: 'web_search', status: 'found', source: 'searxng' },
    { tool: 'web_fetch', status: 'read', source: 'public_https' }]);
  assert.deepEqual(modelRequests.map(m => m.tools?.map(t => t.function.name) ?? []), [['web_search'], ['web_fetch'], []]);
  assert.deepEqual(providerRequests.map(r => [r.url, r.form === null ? null : Object.fromEntries(new URLSearchParams(r.form))]),
    [[index, { q: '开源 项目 动态', format: 'json' }], [article, null]]);
  assert.doesNotMatch(JSON.stringify([...modelRequests, ...providerRequests]), /SYNTHETIC|9900009901|u_Fixture/);
  assert.equal(fs.readFileSync(former, 'utf8'), 'synthetic obsolete bytes that must not even be parsed');
  const read = await x.host.invoke('readAudit', x.event, { ticket, offset: 0 });
  assert.ok(read.logs.rows.some(r => r.operation === 'web_fetch' && r.code === 'read_public_https'));
  assert.ok(read.logs.rows.some(r => r.operation === 'saveSearchIndex' && r.status === 'ok'));
  assert.doesNotMatch(JSON.stringify(read), /SYNTHETIC|example\.com|试运行文档|开源/);
  x.host.login(B);
  assert.equal((await x.status()).search.configured, false);
  const fresh = (await x.status()).ticket;
  assert.equal((await x.host.invoke('readAudit', x.event, { ticket: fresh, offset: 0 })).logs.rows.some(r => r.operation === 'web_fetch'), false);
});

test('Pi wake changes block only the same group and sender until the approved keyword or a directed message', async t => {
  let calls = 0;
  const x = receptionFixture(t, async (_url, req) => {
    calls++;
    const body = JSON.parse(req.body);
    if (body.tools?.[0]?.function.name === 'qq_set_wake_config') return toolReply('qq_set_wake_config', { seconds: 30, keyword: '唤醒测试' });
    return textReply('{"action":"reply","text":"已设置本轮测试的临时潜水"}');
  });
  const setup = await openToolRound(x, { tools: { setWakeConfig: true } });
  const changed = await setup.approve();
  assert.equal(changed.workbench?.toolActivity?.status, 'wake_change_applied');
  let op = setup.options;
  for (const [actor, text, phase, why] of [
    ['u_FixtureC_555555', ' 另一个发言者', 'captured', 'review'],
    [B, ' 普通文字', 'wake_skipped', 'sleeping'],
    [B, ' 唤醒测试', 'captured', 'next_wake_keyword'],
    [B, ' 一般文字', 'captured', 'review']
  ]) {
    await x.host.invoke('stopReception', x.event, op);
    const next = await x.arm(); op = next.options;
    x.echo(x.record(next.calibration, A));
    x.recv(x.record((await x.status()).workbench.prefix + text, actor));
    const b = (await x.status()).workbench;
    assert.equal(b.phase, phase);
    assert.equal(b.wakeReason, why);
  }
  assert.equal(calls, 2);
});

const publicFixture = (contentType, body) => Object.assign(Readable.from([Buffer.from(body)]), { statusCode: 200, headers: { 'content-type': contentType } });

test('isolated model reformulation falls back from independent index failure and reads an RSS result', async t => {
  const chat = [], indexCalls = [], publicCalls = [];
  const index = 'https://search.example.org/search';
  const query = 'large language model releases latest news';
  const article = 'https://techcrunch.com/example-test-post';
  const feed = '<rss><channel><item><title>Large language model releases</title><link>' + article +
    '</link><description>The official release and supported features list.</description></item></channel></rss>';
  const x = receptionFixture(t, async (url, request) => {
    const body = JSON.parse(request.body);
    assert.equal(url, ENDPOINT + '/chat/completions');
    chat.push(body);
    if (chat.length === 1) return toolReply('web_search', { query: 'USER_ROLE_PRIVATE_FIXTURE' }, 'public_search');
    if (chat.length === 2) return textReply(JSON.stringify({ query }));
    if (chat.length === 3) {
      const sources = JSON.parse(body.messages.at(-1).content);
      assert.equal(sources.source, 'public_rss'); assert.equal(sources.fallbackReason, 'public_web_http_failed'); assert.equal(sources.planned, true);
      return toolReply('web_fetch', { result_id: sources.results[0].id }, 'public_read');
    }
    assert.equal(JSON.parse(body.messages.at(-1).content).source, 'public_https');
    assert.match(JSON.parse(body.messages.at(-1).content).text, /公开网页正文/);
    return textReply('{"action":"reply","text":"固定新闻源显示有一条模型发布报道。"}');
  }, undefined, async () => [{ address: '93.184.216.34', family: 4 }], async (url, _ip, _sig, form) => {
    if (url.href === index) { indexCalls.push(Object.fromEntries(new URLSearchParams(form))); return Object.assign(Readable.from([]), { statusCode: 403, headers: {} }); }
    assert.equal(form, null);
    publicCalls.push(url.href);
    if (url.href === article) return publicFixture('text/html', '<html><title>测试文章</title><article>公开网页正文。这里是 synthetic test only，它提供了新模型发布及功能概况的固定测试数据。</article></html>');
    return publicFixture('application/rss+xml', feed);
  });
  const auth = { ticket: (await x.status()).ticket, confirm: true };
  assert.ok((await x.host.invoke('saveSearchIndex', x.event, { ...auth, endpoint: index })).ok);
  x.f.store.saveRoles(A, { active: '测试角色', maxInjectChars: 1000, roles: [{ name: '测试角色', content: 'USER_ROLE_PRIVATE_FIXTURE' }] });
  const r = await openToolRound(x, { tools: { webSearch: true, webFetch: true } }, ' 呼叫 查大模型最新发布的新闻');
  const result = await r.approve();
  assert.equal(result.workbench?.phase, 'draft_ready', JSON.stringify(result));
  assert.deepEqual(result.workbench.toolTrail, [{ tool: 'web_search', status: 'found', source: 'public_rss', planned: true },
    { tool: 'web_fetch', status: 'read', source: 'public_https' }]);
  assert.equal(chat.length, 4);
  assert.equal(chat[1].messages.at(-1).content, '查大模型最新发布的新闻');
  assert.match(chat[0].messages[0].content, /USER_ROLE_PRIVATE_FIXTURE/);
  assert.doesNotMatch(JSON.stringify(chat[1]), /USER_ROLE_PRIVATE_FIXTURE|9900009901|SYNTHETIC/);
  assert.deepEqual(indexCalls, [{ q: query, format: 'json' }]);
  assert.equal(publicCalls.length, 4); assert.ok(publicCalls.includes(article));
  assert.ok(publicCalls.every(u => !u.includes(query)));
});

test('an explicit public link can be read without any search credential', async t => {
  const chat = [], publicCalls = [];
  const article = 'https://techcrunch.com/approved-fixture';
  const x = receptionFixture(t, async (url, request) => {
    assert.equal(url, ENDPOINT + '/chat/completions');
    const body = JSON.parse(request.body); chat.push(body);
    if (chat.length === 1) return toolReply('web_read_link', { link_index: 1 });
    assert.equal(JSON.parse(body.messages.at(-1).content).source, 'public_https');
    return textReply('{"action":"reply","text":"这是提供链接里的报道。"}');
  }, undefined, async () => [{ address: '93.184.216.34', family: 4 }], async url => {
    publicCalls.push(url.href);
    return publicFixture('text/html', '<title>Example</title><article>Fixed fixture article content: enough public text for a constrained published news excerpt.</article>');
  });
  const r = await openToolRound(x, { tools: { webReadLink: true } }, ' 呼叫 帮我读这个链接：' + article);
  const result = await r.approve();
  assert.equal(result.workbench?.phase, 'draft_ready', JSON.stringify(result));
  assert.equal(result.workbench.toolActivity.tool, 'web_read_link');
  assert.deepEqual(publicCalls, [article]);
  assert.deepEqual(chat[0].tools.map(t => t.function.name), ['web_read_link']);
});

test('one-click calibration copy is scoped to current owner and round and never sends a QQ message', async t => {
  const clipboard = [];
  const x = receptionFixture(t, () => assert.fail('copy must not call the model'), undefined, undefined, undefined,
    { clipboard: { writeText: text => clipboard.push(text) } });
  const opts = { ticket: (await x.status()).ticket, confirm: true };
  const begin = () => x.host.invoke('startLiveReception', x.event, { ...opts, groupId: TEST_GROUP, includeKeywords: false });
  const noCue = await x.host.invoke('copyCalibrationCue', x.event, { ...opts, calibration: '龙魂校准-000000000000' });
  assert.equal(noCue.code, 'RECEPTION_NOT_READY');
  const first = (await begin()).workbench.calibration;
  const args = { ...opts, calibration: first };
  const frameCount = x.frames.length;
  assert.equal((await x.host.invoke('copyCalibrationCue', view(), args)).code, 'RECEPTION_NOT_READY');
  assert.equal((await x.host.invoke('copyCalibrationCue', x.event, { ...args, confirm: false })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await x.host.invoke('copyCalibrationCue', x.event, { ...args, calibration: '随意写入' })).code, 'RECEPTION_REVIEW_CHANGED');
  assert.deepEqual(await x.host.invoke('copyCalibrationCue', x.event, args), { ok: true, copied: true });
  assert.deepEqual(clipboard, [first]);
  assert.equal(x.frames.length, frameCount);
  assert.equal((await x.status()).workbench.phase, 'calibrating');
  await x.host.invoke('stopReception', x.event, opts);
  const second = (await begin()).workbench.calibration;
  assert.notEqual(first, second);
  assert.equal((await x.host.invoke('copyCalibrationCue', x.event, args)).code, 'RECEPTION_REVIEW_CHANGED');
  x.echo(x.record(second, A));
  assert.equal((await x.host.invoke('copyCalibrationCue', x.event, { ...opts, calibration: second })).code, 'RECEPTION_NOT_READY');
  assert.deepEqual(clipboard, [first]);
});

test('live queue observes fresh scoped @ traffic, requests no model without review, and copies without sending before passive QQ echo', async t => {
  const requests = [], copied = [];
  const x = receptionFixture(t, async (_url, req) => { requests.push(JSON.parse(req.body)); return textReply('{"action":"reply","text":"队列回复"}'); },
    undefined, undefined, undefined, { clipboard: { writeText: text => copied.push(text) } });
  x.f.store.saveManual(A, { endpoint: ENDPOINT, modelId: MODEL, key: SECRET });
  const opts = { ticket: (await x.status()).ticket, confirm: true };
  const start = () => x.host.invoke('startLiveReception', x.event, { ...opts, groupId: TEST_GROUP, includeKeywords: false });
  const mention = (text, fields = {}) => x.record('', B, { elements: [
    { elementType: 1, textElement: { atType: 2, atNtUid: A, content: '@机器人' } }, { elementType: 1, textElement: { content: text } }
  ], ...fields });
  const init = await start(); assert.equal(init.workbench.reviewMode, 'live');
  x.recv(mention('还未校准'));
  x.echo(x.record(init.workbench.calibration, A));
  assert.equal((await x.status()).workbench.prefix, undefined);
  x.recv(x.record('无 @ 的旁观消息'));
  x.recv(mention('错误群', { peerUid: '11223344' }));
  x.recv(mention('错误窗口'), x.other);
  assert.equal((await x.status()).workbench.phase, 'waiting');
  const first = mention('先略过我'); x.recv(first); x.recv(first);
  x.recv(mention('批准发送草稿'));
  const b = (await x.status()).workbench;
  assert.equal(b.text, '先略过我'); assert.equal(b.queueCount, 1);
  assert.equal(requests.length, 0);
  const advance = await x.host.invoke('advanceReception', x.event, { ...opts, head: b.queueHead });
  assert.equal(advance.workbench.text, '批准发送草稿');
  assert.equal((await x.host.invoke('draftReception', x.event, { ...opts, allowModel: true, reviewId: b.reviewId })).code, 'RECEPTION_REVIEW_CHANGED');
  const approved = await x.host.invoke('draftReception', x.event, { ...opts, allowModel: true, reviewId: advance.workbench.reviewId });
  assert.equal(approved.workbench.draft, '队列回复'); assert.equal(requests.length, 1);
  assert.equal((await x.host.invoke('copyDraftHandoff', x.event, { ...opts, approvalId: 'a'.repeat(64) })).code, 'DELIVERY_PREVIEW_CHANGED');
  const handed = await x.host.invoke('copyDraftHandoff', x.event, { ...opts, approvalId: approved.handoff.approvalId });
  assert.deepEqual(copied, ['队列回复']);
  assert.equal(handed.copied.sent, false);
  assert.equal(handed.workbench.manualProof.status, 'awaiting');
  x.echo(x.record('队列回复', B, { msgTime: Date.now() + 25 }));
  x.echo(x.record('队列回复', A, { msgTime: Date.now() + 25 }), x.other);
  assert.equal((await x.status()).workbench.manualProof.matched, false);
  x.echo(x.record('队列回复', A, { msgTime: Date.now() + 25 }));
  assert.equal((await x.status()).workbench.manualProof.matched, true);
  const paused = await x.host.invoke('changeV2Runtime', x.event, { ...opts, action: 'pause' });
  assert.equal(paused.runtimePaused, true); assert.equal(paused.workbench.phase, 'idle');
  assert.equal((await start()).code, 'V2_PAUSED');
  assert.equal((await x.host.invoke('changeV2Runtime', x.event, { ...opts, action: 'resume' })).workbench.phase, 'idle');
});

test('Pi receives only approved same-speaker local unread and can acknowledge the exact issued cursor, never native QQ', async t => {
  const wire = [];
  const x = receptionFixture(t, async (_url, req) => {
    wire.push(JSON.parse(req.body));
    if (wire.length === 1) return toolReply('qq_get_unread_messages', { limit: 3 });
    if (wire.length === 2) {
      const inbox = JSON.parse(wire[1].messages.at(-1).content);
      assert.equal(inbox.nativeQQ, false);
      assert.deepEqual(inbox.messages.map(row => row.text), ['测试本地未读']);
      return toolReply('qq_mark_read', { throughSeq: inbox.throughSeq });
    }
    const ack = JSON.parse(wire[2].messages.at(-1).content);
    assert.equal(ack.state, 'local_read_only'); assert.equal(ack.nativeQQ, false);
    return textReply('{"action":"reply","text":"已确认本地水位"}');
  });
  const r = await openToolRound(x, { tools: { observedUnread: true, localAck: true } }, ' 呼叫 测试本地未读');
  const countBefore = x.frames.length;
  const result = await r.approve();
  assert.equal(result.workbench?.phase, 'draft_ready', JSON.stringify(result));
  assert.deepEqual(wire.map(w => w.tools?.map(tool => tool.function.name) ?? []), [['qq_get_unread_messages'], ['qq_mark_read'], []]);
  assert.equal(result.workbench.toolTrail.at(-1).status, 'marked_local');
  assert.ok(x.frames.slice(countBefore).every(frame => /^RM_IPCFROM_MAIN/.test(frame[1])), 'observations are not synthetic QQ calls');
});

test('bundled persona image requires local enable and this-turn permission and sends only the bundled input', async t => {
  const dataUrl = 'data:image/jpeg;base64,AAECAw==';
  const wire = [];
  const x = receptionFixture(t, async (_url, request) => {
    const body = JSON.parse(request.body); wire.push(body);
    if (wire.length === 2) {
      assert.equal(body.tools[0].function.name, 'qq_get_self_image');
      return toolReply('qq_get_self_image', {});
    }
    return textReply('{"action":"reply","text":"小鲸鱼形象测试"}');
  }, undefined, undefined, undefined, { builtinAvatar: () => ({ dataUrl, width: 8, height: 8 }) });
  x.f.store.saveRoles(A, { active: WHALE_PERSONA_ID, maxInjectChars: 6000, roles: [] });
  x.f.store.saveV2(A, { ...V2_DEFAULT, minIntervalSeconds: 0 });
  const r = await openToolRound(x, { tools: { getSelfImage: true } });
  assert.equal((await r.approve()).workbench.phase, 'draft_ready');
  assert.equal(wire[0].tools, undefined);
  const r2 = await openToolRound(x, { tools: { getSelfImage: true } });
  const approved = await x.host.invoke('draftReception', x.event, { ...r2.options, allowModel: true,
    allowAvatar: true, reviewId: r2.workbench.reviewId });
  assert.equal(approved.workbench?.toolActivity.tool, 'qq_get_self_image', JSON.stringify(approved));
  assert.equal(wire[2].messages.at(-1).content[1].image_url.url, dataUrl);
  assertProviderVisionBudget(wire[2]);
});

test('real CJS main entry registers only settings handlers and processes login without reading legacy or network', async t => {
  const f = fixture(t); f.old(A);
  const handlers = new Map(), app = new EventEmitter(), require = createRequire(import.meta.url);
  const originalLoad = Module._load, descriptor = Object.getOwnPropertyDescriptor(globalThis, 'LiteLoader');
  let loaded;
  try {
    globalThis.LiteLoader = { path: { data: f.root } };
    Module._load = function load(id, ...rest) {
      if (id === 'electron') return { app, ipcMain: { handle: (name, fn) => handlers.set(name, fn) }, safeStorage: {
        isEncryptionAvailable: () => true,
        decryptString: () => assert.fail('login/status must not decrypt a key')
      } };
      return originalLoad.call(this, id, ...rest);
    };
    loaded = require('../src/main.cjs');
  } finally {
    Module._load = originalLoad;
    if (descriptor) Object.defineProperty(globalThis, 'LiteLoader', descriptor);
    else delete globalThis.LiteLoader;
  }
  assert.deepEqual([...handlers.keys()].sort(), [
    'longhun-next:advanceReception', 'longhun-next:changeV2Runtime', 'longhun-next:copyCalibrationCue', 'longhun-next:copyDraftHandoff', 'longhun-next:draftReception',
    'longhun-next:eraseMemory', 'longhun-next:everythingMemory', 'longhun-next:importLegacy', 'longhun-next:observeWorkbenchVoice', 'longhun-next:readAudit', 'longhun-next:reviewMemory',
    'longhun-next:saveAccess', 'longhun-next:saveConnection', 'longhun-next:saveMemoryPolicy', 'longhun-next:saveRoles', 'longhun-next:saveSearchIndex', 'longhun-next:saveSocialV2',
    'longhun-next:saveV2Tooling', 'longhun-next:setMemorySharing', 'longhun-next:stageWorkbenchImage', 'longhun-next:startAutoReception', 'longhun-next:startLiveReception', 'longhun-next:startReception', 'longhun-next:status',
    'longhun-next:stickerAction', 'longhun-next:stopReception', 'longhun-next:testAutoModel', 'longhun-next:testConnection', 'longhun-next:viewMemory'
  ]);
  const status = handlers.get('longhun-next:status'), window = view();
  assert.deepEqual(await status(view('https://fixture.invalid/index.html#/setting?token=secret')),
    { ok: false, code: 'SETTINGS_ORIGIN_MISMATCH' });
  assert.deepEqual(await status(window), { ok: true, ready: false });
  loaded.onLogin(A);
  const active = await status(window);
  assert.equal(active.ready, true);
  assert.equal(active.configured, false);
  assert.ok(!fs.existsSync(f.own(A)));
  app.emit('before-quit');
  assert.equal((await status(window)).code, 'CONNECTION_HOST_UNAVAILABLE');
});

// The only native surfaces here are EventEmitters. The real Pi adapter and the
// installed preload source run against in-memory transports and a temporary UID.
async function autoFixture(t, fetchImpl, readPage, media={}) {
  const copies = [], x = receptionFixture(t, fetchImpl, undefined,
    async () => [{ address: '93.184.216.34', family: 4 }], readPage ?? (() => assert.fail('unexpected website read')),
    { ...media, clipboard: { writeText: value => copies.push(value) } });
  const claimName = 'longhun-next:claimAutoText', notice = 'longhun-next:auto-ready';
  const route = wc => ({ sender: wc, senderFrame: wc.mainFrame });
  for (const w of [x.wc, x.other]) {
    const handlers = new Map();
    w.ipc = Object.assign(new EventEmitter(), {
      handle(name, fn) { assert.ok(!handlers.has(name)); handlers.set(name, fn); },
      removeHandler(name) { handlers.delete(name); }, handlers
    });
  }
  const { wc } = x, auth = { ticket: (await x.status()).ticket, confirm: true };
  const start = (patch = {}, from = x.event) => x.host.invoke('startAutoReception', from, { ...auth, groupId: TEST_GROUP, ...patch });
  const configure = () => x.f.store.saveManual(A, { endpoint: ENDPOINT, modelId: MODEL, key: SECRET });
  const ack = (id, result = 0, target = wc) => target.send('RM_IPCFROM_MAIN' + target.id, { callbackId: id }, { result });
  const mention = (text, fields = {}) => x.record('', B, { elements: [
    { elementType: 1, textElement: { atType: 2, atNtUid: A, content: '@机器人' } },
    ...(text ? [{ elementType: 1, textElement: { content: text } }] : [])
  ], ...fields });
  const ready = () => x.frames.filter(f => f[1] === notice);
  function cueRequest(cue) {
    const body = { msgId: '7123456789012345678', peer: { chatType: 2, peerUid: TEST_GROUP, guildId: '' },
      msgElements: [{ elementType: 1, elementId: '', textElement: { content: cue } }], msgAttributeInfos: new Map() };
    wc.ipc.emit('RM_IPCFROM_RENDERER' + wc.id, route(wc),
      { type: 'request', eventName: 'ntApi', peerId: wc.id, callbackId: 'fixture-calibration' },
      { cmdName: 'nodeIKernelMsgService/sendMsg', cmdType: 'invoke', payload: [body, undefined] });
    return x.record(cue, A, { msgId: body.msgId });
  }
  async function calibrate(patch) {
    const armed = await start(patch);
    assert.equal(armed.ok, true, armed.code);
    assert.equal(armed.workbench.reviewMode, 'auto');
    assert.equal(armed.workbench.phase, 'calibrating');
    const cue = armed.workbench.calibration;
    assert.match(cue, /^龙魂校准-[a-f0-9]{12}$/);
    const own = cueRequest(cue);
    x.echo(own);
    assert.equal((await x.status()).workbench.phase, 'calibrating', 'a local echo alone cannot arm auto replies');
    ack('fixture-calibration');
    assert.equal((await x.status()).workbench.phase, 'waiting');
    return cue;
  }
  return { ...x, auth, start, configure, ack, mention, calibrate, ready, route, claimName, notice, copies };
}

async function untilAuto(check, diagnostic) {
  const deadline = Date.now() + 3000;
  while (!check() && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 5));
  assert.ok(check(), diagnostic);
}

test('auto pilot requires a trusted confirmed current login and the one assigned group, even if another group is allowed', async t => {
  const x = await autoFixture(t);
  assert.equal((await x.status()).workbench.phase, 'idle');
  assert.equal(x.wc.ipc.handlers.size, 0);
  assert.equal((await x.start({}, view('https://fixture.invalid/#/setting'))).code, 'SETTINGS_NOT_TRUSTED');
  assert.equal((await x.start({ confirm: false })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await x.start({ ticket: 'stale' })).code, 'CONNECTION_SESSION_CHANGED');
  assert.equal((await x.start({ includeKeywords: true })).ok, false);
  assert.equal((await x.start()).code, 'CONNECTION_NOT_CONFIGURED');
  x.configure();
  x.f.store.saveAccess(A, { allowGroups: [TEST_GROUP, '123456789'], denyGroups: [TEST_GROUP] });
  assert.equal((await x.start({ groupId: '123456789' })).code, 'ACCESS_GROUP_DENIED');
  assert.equal((await x.start()).code, 'ACCESS_GROUP_DENIED');
  x.f.store.saveAccess(A, { allowGroups: [TEST_GROUP], denyGroups: [] });
  x.f.store.saveV2Tooling(A, { ...DEFAULT_V2_TOOLING, wakeOnMention: false });
  assert.equal((await x.start()).code, 'AUTO_MENTION_REQUIRED');
  x.f.store.saveV2Tooling(A, DEFAULT_V2_TOOLING);
  await x.host.invoke('changeV2Runtime', x.event, { ...x.auth, action: 'pause' });
  assert.equal((await x.start()).code, 'V2_PAUSED');
  await x.host.invoke('changeV2Runtime', x.event, { ...x.auth, action: 'resume' });
  assert.equal((await x.status()).workbench.phase, 'idle');
  await x.arm();
  assert.equal((await x.start()).code, 'RECEPTION_ALREADY_RUNNING');
  assert.equal(x.ready().length, 0);
  assert.equal(x.f.decrypts.length, 0);
});

test('one real @ goes through Pi and the isolated preload, with a single claim and two independent delivery proofs', async t => {
  const requests = [], outbound = [], claims = [];
  const x = await autoFixture(t, async (_url, req) => {
    requests.push(JSON.parse(req.body));
    return textReply('{"action":"reply","text":"这是本轮的自动答复"}');
  });
  x.configure();
  x.f.store.saveV2Tooling(A, { ...DEFAULT_V2_TOOLING, keywords: ['唤醒词'], tools: {
    ...DEFAULT_V2_TOOLING.tools, webSearch: true, webFetch: true, webReadLink: true, getImages: true, waitMessages: true,
    previewMessage: true, reportFeedback: true, memoryQuery: true, memoryAppend: true, setWakeConfig: true, observedRecent: true
  } });
  x.f.store.saveMemoryPolicy(A, { ...DEFAULT_MEMORY_POLICY, enabled: true });
  const { createMemoryStore } = await import('../src/memory-store.js');
  const memory = createMemoryStore({ location: x.f.store.memoryLocation, getAccess: x.f.store.readAccess });
  const scope = memory.scopeOf(A, TEST_GROUP, B);
  try { memory.commit(scope, { eventId: '88888', reply: { u: 'PREVIOUS_PRIVATE_TURN', a: 'OLD_MEMORY_FIXTURE' } }); }
  finally { memory.close(); }
  const cue = await x.calibrate();
  assert.equal((await x.host.invoke('startReception', x.event, x.auth)).ok, false);
  assert.equal((await x.host.invoke('startLiveReception', x.event, { ...x.auth, groupId: TEST_GROUP, includeKeywords: true })).ok, false);
  x.recv(x.record('唤醒词 呼叫 @机器人'));
  x.recv(x.mention('其他群', { peerUid: '123456789' }));
  x.recv(x.mention('自己的消息', { senderUid: A }));
  x.recv(x.mention('过期', { msgTime: Math.floor(Date.now() / 1000) - 180 }));
  x.recv(x.mention('另一个窗口'), x.other);
  x.recv(x.mention(cue));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 0);
  const m = x.mention('本轮可见的输入 https://example.com/');
  x.recv(m); x.recv(m);
  await untilAuto(() => x.ready().length > 0, 'expected a renderer claim invitation');
  const work = (await x.status()).workbench;
  assert.equal(work.phase, 'sending');
  assert.equal(work.auto.sent, 0);
  assert.equal((await x.host.invoke('draftReception', x.event, { ...x.auth, allowModel: true, reviewId: 'forged' })).ok, false);
  assert.equal((await x.host.invoke('copyDraftHandoff', x.event, { ...x.auth, approvalId: 'forged' })).ok, false);
  assert.deepEqual(x.copies, []);
  assert.equal(requests.length, 1);
  assert.deepEqual(requests[0].tools.map(t => t.function.name).sort(), ['web_read_link', 'web_search']);
  assert.match(JSON.stringify(requests[0].messages), /本轮可见的输入/);
  assert.doesNotMatch(JSON.stringify(requests), /PREVIOUS_PRIVATE_TURN|OLD_MEMORY_FIXTURE|u_Fixture|SYNTHETIC|龙魂校准-|9900009901/);
  const [[id, , nonce]] = x.ready();
  assert.equal(id, x.wc.id);
  const claim = x.wc.ipc.handlers.get(x.claimName);
  assert.equal(typeof claim, 'function');
  assert.equal(await claim(x.route(x.other), { nonce }), null);
  assert.equal(await claim({ sender: x.wc, senderFrame: { url: x.wc.mainFrame.url } }, { nonce }), null);
  const { runInNewContext } = await import('node:vm');
  const ipcRenderer = new EventEmitter();
  ipcRenderer.invoke = async (name, data) => {
    claims.push([name, structuredClone(data)]);
    return structuredClone(await x.wc.ipc.handlers.get(name)(x.route(x.wc), structuredClone(data)));
  };
  ipcRenderer.send = (...args) => {
    outbound.push(structuredClone(args));
    x.wc.ipc.emit(args[0], x.route(x.wc), ...args.slice(1));
  };
  runInNewContext(fs.readFileSync(new URL('../src/preload.js', import.meta.url), 'utf8'), {
    process: { isMainFrame: true }, require: name => {
      assert.equal(name, 'electron'); return { ipcRenderer, contextBridge: { exposeInMainWorld() {} } };
    }
  });
  const [deliver] = ipcRenderer.listeners(x.notice);
  await deliver({ senderId: 0 }, nonce); await deliver({ senderId: 0 }, nonce);
  assert.deepEqual(claims, [[x.claimName, { nonce }]]);
  assert.equal(await claim(x.route(x.wc), { nonce }), null, 'the host must independently consume the nonce');
  assert.equal(outbound.length, 1);
  const [[channel, meta, packet]] = outbound, body = packet.payload[0];
  assert.equal(channel, 'RM_IPCFROM_RENDERER' + x.wc.id);
  assert.equal(packet.cmdName, 'nodeIKernelMsgService/sendMsg');
  assert.deepEqual(body.peer, { chatType: 2, peerUid: TEST_GROUP, guildId: '' });
  assert.deepEqual(body.msgElements, [{ elementType: 1, elementId: '', textElement: { content: '这是本轮的自动答复' } }]);
  x.ack(meta.callbackId);
  x.echo(x.record('同 ID 但文案错误', A, { msgId: body.msgId }));
  x.echo(x.record('这是本轮的自动答复', B, { msgId: body.msgId }));
  assert.equal((await x.status()).workbench.auto.sent, 0, 'callback alone cannot count as a confirmed reply');
  x.echo(x.record('这是本轮的自动答复', A, { msgId: body.msgId }));
  const status = await x.status();
  assert.equal(status.workbench.phase, 'waiting');
  assert.equal(status.workbench.auto.sent, 1);
  assert.equal(status.handoff, null);
  x.recv(m); await new Promise(resolve => setImmediate(resolve));
  assert.equal(x.ready().length, 1);
  assert.equal(requests.length, 1);
  try { assert.equal(memory.view(A, scope.id).selected.episodeCount, 1); } finally { memory.close(); }
  const audit = (await x.host.invoke('readAudit', x.event, { ticket: x.auth.ticket, offset: 0 })).logs.rows;
  assert.ok(audit.some(r => r.operation === 'startAutoReception' && r.status === 'ok'));
  assert.equal(audit.filter(r => r.operation === 'autoDeliveryCheck' && r.code === 'wire_matched').length, 1);
  assert.equal(audit.filter(r => r.operation === 'autoReply' && r.status === 'ok' && r.code === 'callback_and_echo').length, 1);
  assert.doesNotMatch(JSON.stringify(audit), /本轮可见的输入|本轮的自动答复|龙魂校准-|example\.com|u_Fixture|SYNTHETIC/);
  await x.host.invoke('stopReception', x.event, x.auth);
  assert.equal(x.wc.send, x.original);
  assert.equal(x.wc.ipc.handlers.size, 0);
  assert.equal((await x.status()).autoSummary.sent, 1);
  const {readRun}=await import('../scripts/verify-auto-run.mjs');
  const folder=x.f.store.auditLocation(A);
  const check=readRun(fs.readdirSync(folder).filter(f=>f.endsWith('.jsonl')).map(f=>path.join(folder,f)));
  assert.equal(check.localChainVerified,true,JSON.stringify(check));
  assert.equal(check.recipientVerified,false);
  assert.equal(check.wireConfirmed,1);
});

test('an automatic @ can use the enabled direct reader with Pi, but cannot expose disabled search or conversation tools', async t => {
  const calls = [], pages = [];
  const x = await autoFixture(t, async (_url, req) => {
    const body = JSON.parse(req.body); calls.push(body);
    return calls.length === 1 ? toolReply('web_read_link', { link_index: 1 }) : textReply('{"action":"reply","text":"这是公开说明文档。"}');
  }, async url => {
    pages.push(url.href);
    return publicFixture('text/html', '<title>Example fixture</title><article>Public information for an explicit approved link, supplied by the offline test fixture.</article>');
  });
  x.configure();
  x.f.store.saveV2Tooling(A, { ...DEFAULT_V2_TOOLING, tools: { ...DEFAULT_V2_TOOLING.tools, webReadLink: true, getPrompt: true, localAck: true, observedUnread: true } });
  await x.calibrate();
  x.recv(x.mention('请读 https://example.com/'));
  await untilAuto(() => x.ready().length > 0, 'no draft after the simulated web tool return');
  assert.deepEqual(calls.map(c => c.tools?.map(t => t.function.name) ?? []), [['web_read_link'], []]);
  assert.deepEqual(pages, ['https://example.com/']);
  assert.equal(JSON.parse(calls[1].messages.at(-1).content).status, 'read');
  const audit = (await x.host.invoke('readAudit', x.event, { ticket: x.auth.ticket, offset: 0 })).logs.rows;
  assert.ok(audit.some(r => r.operation === 'web_read_link' && r.code === 'read_public_https'));
  const claim = x.wc.ipc.handlers.get(x.claimName);
  await x.host.invoke('stopReception', x.event, x.auth);
  assert.equal(await claim(x.route(x.wc), { nonce: x.ready()[0][2] }), null, 'a late private claim cannot revive a stopped run');
});

test('stop, pause, access revocation and login rotation each cancel the Pi request before automatic dispatch', async t => {
  for (const reason of ['stop', 'pause', 'revoke', 'switch', 'sameUid']) {
    const pending = deferred(); let signal, calls = 0;
    const x = await autoFixture(t, async (_url, request) => { calls++; signal = request.signal; return pending.promise; });
    x.configure(); await x.calibrate();
    x.recv(x.mention(''));
    await untilAuto(() => !!signal, 'a real bare @ should reach the scoped model');
    if (reason === 'stop') await x.host.invoke('stopReception', x.event, x.auth);
    else if (reason === 'pause') await x.host.invoke('changeV2Runtime', x.event, { ...x.auth, action: 'pause' });
    else if (reason === 'revoke') await x.host.invoke('saveAccess', x.event, { ...x.auth, config: { allowGroups: [], denyGroups: [] } });
    else x.host.login(reason === 'switch' ? B : A);
    pending.resolve(textReply('{"action":"reply","text":"不能发送的过期答复"}'));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal((await x.status()).workbench.phase, 'idle', reason);
    assert.equal(signal.aborted, true, reason);
    assert.equal(calls, 1, reason);
    assert.equal(x.ready().length, 0, reason);
    assert.equal(x.wc.ipc.handlers.size, 0, reason);
    assert.equal(x.wc.send, x.original, reason);
  }
});

test('second trusted settings window sees only pilot status and can emergency-stop without seeing the cue', async t => {
  const x = await autoFixture(t), other = view(); x.configure();
  const { workbench } = await x.start();
  assert.equal(workbench.phase, 'calibrating');
  const shadow = (await x.host.invoke('status', other)).workbench;
  assert.equal(shadow.anotherWindow, true); assert.equal(shadow.calibration, undefined);
  assert.equal(shadow.reviewMode, 'auto'); assert.equal(shadow.phase, 'calibrating');
  assert.equal((await x.host.invoke('copyCalibrationCue', other, { ...x.auth, calibration: workbench.calibration })).ok, false);
  assert.deepEqual(x.copies, []);
  const stopped = await x.host.invoke('stopReception', other, x.auth);
  assert.equal(stopped.autoSummary.lastCode, 'stopped'); assert.equal((await x.status()).workbench.phase, 'idle');
  assert.equal(x.wc.send, x.original);
});

test('a settings change from another instance after Pi finishes but before the claim cannot authorize the old reply', async t => {
  const x = await autoFixture(t, async () => textReply('{"action":"reply","text":"准备好的答复"}'));
  x.configure(); await x.calibrate(); x.recv(x.mention('测试'));
  await untilAuto(() => !!x.ready().length, 'claim notice missing');
  const claim = x.wc.ipc.handlers.get(x.claimName), nonce = x.ready()[0][2];
  x.f.store.saveManual(A, { endpoint: ENDPOINT, modelId: MODEL, key: SECRET_B });
  assert.equal(await claim(x.route(x.wc), { nonce }), null);
  assert.equal(x.wc.ipc.handlers.size, 0); assert.equal(x.wc.send, x.original);
  assert.equal((await x.status()).autoSummary.lastCode, 'cancelled');
  assert.deepEqual(x.frames.filter(f => f[1] === 'longhun-next:auto-cancel'), [[x.wc.id, 'longhun-next:auto-cancel', nonce]]);
});

test('automatic @ search can read one public RSS result and release only the final plain answer, never the source or instructions', async t => {
  const calls = [], pages = [], article = 'https://techcrunch.com/fixture-story';
  const x = await autoFixture(t, async (_, req) => {
    const prompt = JSON.parse(req.body); calls.push(prompt);
    if (calls.length === 1) return toolReply('web_search', { query: 'AI 新闻' }, 'search_fixture');
    if (calls.length === 2) {
      const listing = JSON.parse(prompt.messages.at(-1).content);
      assert.equal(listing.source, 'public_rss');
      return toolReply('web_fetch', { result_id: listing.results[0].id }, 'fetch_fixture');
    }
    const excerpt = JSON.parse(prompt.messages.at(-1).content);
    assert.equal(excerpt.source, 'public_https'); assert.match(excerpt.text, /离线演示/);
    return textReply('{"action":"reply","text":"报道介绍了新模型的公开演示。"}');
  }, async url => {
    pages.push(url.href);
    if (url.href === article) return publicFixture('text/html', '<title>公开报道</title><article>本篇报道介绍了新模型的离线演示。This is synthetic public content for an isolated test only.</article>');
    return publicFixture('application/rss+xml', '<rss><channel><item><title>AI 新闻</title><link>' + article + '</link><description>公开报道</description></item></channel></rss>');
  });
  x.configure(); x.f.store.saveV2Tooling(A, { ...DEFAULT_V2_TOOLING,
    tools: { ...DEFAULT_V2_TOOLING.tools, webSearch: true, webFetch: true, webReadLink: true } });
  await x.calibrate(); x.recv(x.mention('查一下 AI 新闻，读一篇正文再总结'));
  await untilAuto(() => !!x.ready().length, 'missing single grant after the two web tools');
  assert.equal(calls.length, 3); assert.match(calls[0].messages[0].content, /自动发到原群/);
  assert.equal(pages.filter(v => v === article).length, 1);
  assert.deepEqual((await x.status()).workbench.toolTrail.map(r => r.tool), ['web_search', 'web_fetch']);
  const job = x.wc.ipc.handlers.get(x.claimName)(x.route(x.wc), { nonce: x.ready()[0][2] });
  assert.equal(job.text, '报道介绍了新模型的公开演示。');
  assert.doesNotMatch(JSON.stringify(job), /离线演示|techcrunch|SYNTHETIC|u_Fixture/);
  x.echo(x.record(job.text, A, { msgId: job.msgId })); x.ack(job.callbackId);
  assert.equal((await x.status()).workbench.auto.sent, 1);
});

test('consented no-send probe runs Pi with the current web flags, but never arms QQ or exposes answers in the UI/audit', async t => {
  const calls = [], network = [], article = 'https://techcrunch.com/fixture-test';
  const x = await autoFixture(t, async (_url, req) => {
    const body = JSON.parse(req.body); calls.push(body);
    if (calls.length === 1) return Response.json({ choices: [{ finish_reason: 'tool_calls', message: { role: 'assistant',
      content: '不允许发布的工具前言', reasoning_content: 'PRIVATE_REASONING_FIXTURE', tool_calls: [{ id: 'search_p', type: 'function',
        function: { name: 'web_search', arguments: '{"query":"AI 新闻"}' } }] } }] });
    if (calls.length === 2) return toolReply('web_fetch', { result_id: JSON.parse(body.messages.at(-1).content).results[0].id }, 'read_p');
    return Response.json({ choices: [{ finish_reason: 'stop', message: { role: 'assistant', tool_calls: [],
      content: '{"action":"reply","text":"模拟测试完成，不是实际消息。"}' } }] });
  }, async url => {
    network.push(url.href);
    if (url.href === article) return publicFixture('text/html', '<title>公开报道</title><article>此处是离线自检用的文章段落。Synthetic public fixture to check follow-up parsing and final response isolation.</article>');
    return publicFixture('application/rss+xml', '<rss><channel><item><title>AI 新闻</title><link>' + article + '</link><description>公开报道</description></item></channel></rss>');
  });
  x.configure();
  x.f.store.saveV2Tooling(A, { ...DEFAULT_V2_TOOLING, tools: { ...DEFAULT_V2_TOOLING.tools,
    webSearch: true, webFetch: true, webReadLink: true, previewMessage: true, getImages: true, memoryAppend: true } });
  x.f.store.saveMemoryPolicy(A, { ...DEFAULT_MEMORY_POLICY, enabled: true });
  const probe = (args = x.auth, from = x.event) => x.host.invoke('testAutoModel', from, args);
  assert.equal((await probe({ ...x.auth, text: 'do not use' })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await probe({ ...x.auth, confirm: false })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await probe({ ...x.auth, ticket: 'stale' })).code, 'CONNECTION_SESSION_CHANGED');
  assert.equal((await probe(x.auth, view('https://fixture.invalid/#/setting'))).code, 'SETTINGS_NOT_TRUSTED');
  assert.equal(calls.length, 0);
  const result = await probe();
  assert.deepEqual(result, { ok: true, replyReady: true, toolTrail: [
    { tool: 'web_search', status: 'found', source: 'public_rss' }, { tool: 'web_fetch', status: 'read', source: 'public_https' } ] });
  assert.equal(calls.length, 3);
  assert.match(calls[0].messages.at(-1).content, /AI 新闻/);
  assert.deepEqual(calls.map(x => x.tools?.map(t => t.function.name) ?? []), [['web_search'], ['web_fetch'], []]);
  assert.doesNotMatch(JSON.stringify(calls), /PRIVATE_REASONING_FIXTURE|不允许发布的工具前言|9900009901|u_Fixture|SYNTHETIC/);
  assert.equal(network.filter(url => url === article).length, 1);
  assert.equal(x.wc.send, x.original); assert.equal(x.wc.ipc.handlers.size, 0); assert.equal(x.frames.length, 0);
  assert.deepEqual(x.copies, []); assert.equal((await x.status()).workbench.phase, 'idle');
  const logs = (await x.host.invoke('readAudit', x.event, { ticket: x.auth.ticket, offset: 0 })).logs.rows;
  assert.equal(logs.filter(r => r.operation === 'probeModel' && r.status === 'ok').length, 3);
  assert.ok(logs.some(r => r.operation === 'probe_web_fetch' && r.code === 'read_public_https'));
  assert.ok(!logs.some(r => ['autoDispatch','autoDecision','autoReply','web_search','web_fetch'].includes(r.operation)));
  assert.doesNotMatch(JSON.stringify([result, logs]), /真实消息|模拟测试完成|工具前言|AI 新闻|u_Fixture|SYNTHETIC|techcrunch/);
});

test('HTTP 429 and length errors survive Pi in self check and real auto mode as safe enum diagnostics, not model bodies', async t => {
  for (const [code, response] of [
    ['MODEL_HTTP_429', () => new Response('SECRET_BODY_DO_NOT_LOG', { status: 429 })],
    ['MODEL_RESPONSE_TRUNCATED', () => Response.json({ choices: [{ finish_reason: 'length', message: { role: 'assistant', content: 'SECRET_BODY_DO_NOT_LOG' } }] })],
    ['MODEL_NETWORK_FAILED', () => { throw Object.assign(new Error('SECRET_BODY_DO_NOT_LOG'), { code: 'UNSAFE_RAW_CODE' }); }],
  ]) {
    let calls = 0;
    const x = await autoFixture(t, async () => { calls++; return response(); });
    x.configure();
    assert.deepEqual(await x.host.invoke('testAutoModel', x.event, x.auth), { ok: false, code });
    assert.equal(calls, 1); assert.equal(x.frames.length, 0);
    await x.calibrate(); x.recv(x.mention('私密模拟样本'));
    await untilAuto(() => x.wc.send === x.original, 'automatic failure must disarm');
    const status = await x.status();
    assert.equal(status.workbench.phase, 'idle'); assert.equal(status.autoSummary.detailCode, code);
    assert.equal(status.autoSummary.lastCode, 'model_failed'); assert.equal(status.autoSummary.sent, 0);
    assert.equal(calls, 2); assert.equal(x.ready().length, 0);
    const logs = (await x.host.invoke('readAudit', x.event, { ticket: x.auth.ticket, offset: 0 })).logs.rows;
    for (const operation of ['testAutoModel', 'probeModel', 'autoModel', 'autoDecision']) {
      assert.ok(logs.some(r => r.operation === operation && r.status === 'failed' && r.code === code), operation + ' ' + code);
    }
    assert.doesNotMatch(JSON.stringify([logs, status.autoSummary]), /SECRET_BODY_DO_NOT_LOG|UNSAFE_RAW_CODE|私密模拟样本/);
  }
});

test('no-send probe and listening cannot overlap; the probe aborts on a new login, even for the same UID', async t => {
  const entered = deferred(), response = deferred(); let active;
  const x = await autoFixture(t, async (_, request) => { active = request.signal; entered.resolve(); return response.promise; });
  x.configure(); await x.calibrate();
  assert.equal((await x.host.invoke('testAutoModel', x.event, x.auth)).code, 'RECEPTION_ALREADY_RUNNING');
  await x.host.invoke('stopReception', x.event, x.auth);
  const testRun = x.host.invoke('testAutoModel', x.event, x.auth);
  await entered.promise;
  assert.equal((await x.status()).testing, true);
  assert.equal((await x.start()).code, 'CONNECTION_BUSY');
  assert.equal((await x.host.invoke('testAutoModel', x.event, x.auth)).code, 'CONNECTION_BUSY');
  x.host.login(A);
  response.resolve(textReply('{"action":"reply","text":"来迟了"}'));
  assert.equal((await testRun).ok, false); assert.equal(active.aborted, true);
  assert.equal((await x.status()).testing, false); assert.equal(x.ready().length, 0);
});

test('no-send probe rejects unsafe automatic text and never counts a plain reply as a search', async t => {
  for (const [text, expected] of [['普通文字', { ok: true, replyReady: true, toolTrail: [] }],
    ['https://example.com/ 不能直接发', { ok: false, code: 'AUTO_REPLY_UNSAFE' }]]) {
    const x = await autoFixture(t, async () => textReply(JSON.stringify({ action: 'reply', text })));
    x.configure();
    assert.deepEqual(await x.host.invoke('testAutoModel', x.event, x.auth), expected);
    assert.equal(x.frames.length, 0); assert.equal(x.wc.send, x.original);
  }
});

// A compatible provider may ignore parallel_tool_calls:false. Use a synthetic JSON
// index so every external request (including discarded queries/pages) is observable.
async function batchedWebFixture(t, badTail = '') {
  const calls = [], http = [], index = 'https://search.example.org/search';
  const articles = ['https://public.example.com/release-a', 'https://public.example.com/release-b'];
  const batched = (name, args) => Response.json({ choices: [{ finish_reason: 'tool_calls', message: {
    role: 'assistant', content: 'PRIVATE_BATCH_PREFACE', reasoning_content: 'PRIVATE_BATCH_REASONING',
    tool_calls: args.map((value, i) => ({ type: 'function', index: i, id: name + (i ? '_unused' : '_chosen'),
      function: { name, arguments: JSON.stringify(value) } }))
  } }] });
  const x = await autoFixture(t, async (_url, req) => {
    const body = JSON.parse(req.body); calls.push(body);
    if (calls.length === 1) return batched('web_search', [{ query: 'AI 新闻' }, { query: badTail === 'query' ? SECRET : 'AI 技术进展' }]);
    if (calls.length === 2) {
      const rows = JSON.parse(body.messages.at(-1).content).results;
      const forged = ['a', 'b', 'c'].map(c => 'web_' + c.repeat(32)).find(id => !rows.some(r => r.id === id));
      return batched('web_fetch', [{ result_id: rows[0].id }, { result_id: badTail === 'result' ? forged : rows[1].id }]);
    }
    return textReply('{"action":"reply","text":"第一篇报道说明了新的测试进展。"}');
  }, async (url, _ip, _signal, form) => {
    http.push([url.href, form === null ? null : Object.fromEntries(new URLSearchParams(form))]);
    if (url.href === index) return publicFixture('application/json', JSON.stringify({ results: articles.map((url, i) =>
      ({ url, title: 'AI 新闻 ' + (i + 1), content: '合成索引摘要 ' + (i + 1) })) }));
    const marker = url.href === articles[0] ? 'FIRST_PAGE_ONLY' : 'UNSELECTED_PAGE';
    return publicFixture('text/html', '<title>新闻</title><article>' + marker + ' — offline public article content, long enough to produce a readable excerpt.</article>');
  });
  x.configure();
  x.f.store.saveSearchIndex(A, index);
  x.f.store.saveV2Tooling(A, { ...DEFAULT_V2_TOOLING, tools: { ...DEFAULT_V2_TOOLING.tools, webSearch: true, webFetch: true } });
  const logs = async () => (await x.host.invoke('readAudit', x.event, { ticket: x.auth.ticket, offset: 0 })).logs.rows;
  return { ...x, calls, http, logs, index, articles };
}

for (const mode of ['probe', 'auto']) test(`${mode}: Pi reduces two web batches to one exact search and one first-page read`, async t => {
  const x = await batchedWebFixture(t), operation = mode === 'probe' ? 'probeModel' : 'autoModel';
  let result;
  if (mode === 'probe') {
    result = await x.host.invoke('testAutoModel', x.event, x.auth);
    assert.deepEqual(result, { ok: true, replyReady: true, toolTrail: [
      { tool: 'web_search', status: 'found', source: 'searxng' }, { tool: 'web_fetch', status: 'read', source: 'public_https' } ] });
    assert.deepEqual(x.frames, []); assert.equal(x.wc.send, x.original); assert.equal(x.wc.ipc.handlers.size, 0);
    assert.equal((await x.status()).workbench.phase, 'idle');
  } else {
    await x.calibrate();
    const mention = x.mention('请查一条 AI 新闻并阅读报道');
    x.recv(mention); x.recv(mention);
    await untilAuto(() => x.ready().length > 0 || x.wc.send === x.original, 'batch did not finish');
    assert.equal(x.ready().length, 1);
    const [[wcId, , nonce]] = x.ready(); assert.equal(wcId, x.wc.id);
    const claim = x.wc.ipc.handlers.get(x.claimName);
    const job = await claim(x.route(x.wc), { nonce });
    assert.equal(job.text, '第一篇报道说明了新的测试进展。'); assert.equal(job.groupId, TEST_GROUP);
    assert.equal(await claim(x.route(x.wc), { nonce }), null);
    x.ack(job.callbackId); x.echo(x.record(job.text, A, { msgId: job.msgId }));
    result = (await x.status()).workbench;
    assert.equal(result.phase, 'waiting'); assert.equal(result.auto.sent, 1);
    await x.host.invoke('stopReception', x.event, x.auth);
  }
  assert.deepEqual(x.copies, []);
  assert.equal(x.calls.length, 3, 'no retry, parallel continuation or query rewrite');
  assert.deepEqual(x.calls.map(r => r.parallel_tool_calls), [false, false, undefined]);
  assert.deepEqual(x.calls.map(r => r.tools?.map(tool => tool.function.name) ?? []), [['web_search'], ['web_fetch'], []]);
  assert.deepEqual(x.http, [[x.index, { q: 'AI 新闻', format: 'json' }], [x.articles[0], null]]);
  const searchResult = JSON.parse(x.calls[1].messages.at(-1).content);
  assert.equal(searchResult.results.length, 2);
  const last = x.calls[2].messages;
  const selected = last.flatMap(m => m.tool_calls ?? []);
  assert.deepEqual(selected.map(c => [c.id, c.function.name, JSON.parse(c.function.arguments)]), [
    ['web_search_chosen', 'web_search', { query: 'AI 新闻' }],
    ['web_fetch_chosen', 'web_fetch', { result_id: searchResult.results[0].id }]
  ]);
  assert.deepEqual(last.filter(m => m.role === 'tool').map(m => m.tool_call_id), ['web_search_chosen', 'web_fetch_chosen']);
  assert.match(JSON.parse(last.at(-1).content).text, /FIRST_PAGE_ONLY/);
  assert.doesNotMatch(JSON.stringify(x.calls), /_unused|AI 技术进展|UNSELECTED_PAGE|PRIVATE_BATCH|SYNTHETIC|u_Fixture|9900009901/);
  const logs = await x.logs();
  for (const tool of ['web_search', 'web_fetch']) {
    assert.equal(logs.filter(r => r.operation === operation && r.status === 'observed' && r.code === 'batch_reduced_' + tool).length, 1);
    assert.equal(logs.filter(r => r.operation === (mode === 'probe' ? 'probe_' : '') + tool && r.status === 'observed').length, 1);
  }
  assert.equal(logs.filter(r => r.operation === 'autoDispatch').length, mode === 'probe' ? 0 : 1);
  assert.doesNotMatch(JSON.stringify([logs, result]), /AI 新闻|AI 技术进展|PRIVATE_BATCH|第一篇报道|FIRST_PAGE_ONLY|example\.org|example\.com|web_[a-f0-9]{32}|SYNTHETIC|u_Fixture/);
});

test('a forbidden search tail or fabricated follow-up result ID invalidates the whole batch before its first effect', async t => {
  for (const tail of ['query', 'result']) {
    const x = await batchedWebFixture(t, tail);
    const outcome = await x.host.invoke('testAutoModel', x.event, x.auth);
    assert.deepEqual(outcome, { ok: false, code: 'PI_TOOL_ARGUMENTS_INVALID' });
    assert.equal(x.calls.length, tail === 'query' ? 1 : 2);
    assert.deepEqual(x.http, tail === 'query' ? [] : [[x.index, { q: 'AI 新闻', format: 'json' }]]);
    assert.deepEqual(x.frames, []); assert.deepEqual(x.copies, []);
    const logs = await x.logs();
    assert.ok(logs.some(r => r.operation === 'probeModel' && r.status === 'failed' && r.code === 'PI_TOOL_ARGUMENTS_INVALID'));
    const rejected = tail === 'query' ? 'web_search' : 'web_fetch';
    assert.ok(!logs.some(r => r.operation === 'probe_' + rejected || r.code === 'batch_reduced_' + rejected));
    assert.doesNotMatch(JSON.stringify(logs), /PRIVATE_BATCH|SYNTHETIC|web_[a-f0-9]{32}|example\.org|AI 新闻/);
  }
});

// Replay the observed four-step path: chat -> isolated query planning -> RSS
// result selection -> final answer after the page excerpt. All data is synthetic.
const whaleDigest = '这篇报道介绍了新模型在中文摘要任务上的进展。';
async function whaleWebAnswerFixture(t, answer, stage = 'read') {
  const calls = [], pages = [], article = 'https://techcrunch.com/digest-compat-fixture';
  const x = await autoFixture(t, async (_url, request) => {
    const body = JSON.parse(request.body); calls.push(body);
    if (stage === 'none') return textReply(answer);
    if (calls.length === 1) return toolReply('web_search', { query: 'language model launches' }, 'whale_search');
    if (calls.length === 2) return textReply('{"query":"AI 新闻"}');
    if (calls.length === 3 && stage !== 'found') {
      const hit = JSON.parse(body.messages.at(-1).content).results[0];
      return toolReply('web_fetch', { result_id: hit.id }, 'whale_fetch');
    }
    return textReply(answer);
  }, async url => {
    pages.push(url.href);
    if (url.href !== article) return publicFixture('application/rss+xml', '<rss><channel><item><title>AI 新闻</title><link>' +
      article + '</link><description>供离线测试使用的报道</description></item></channel></rss>');
    if (stage === 'failed') return Object.assign(Readable.from([]), { statusCode: 403, headers: {} });
    return publicFixture('text/html', '<title>测试报道</title><article>新模型在中文摘要任务上取得了进展。OFFLINE_ARTICLE_ONLY: fixed public excerpt for the whale compatibility test.</article>');
  });
  x.configure();
  x.f.store.saveRoles(A, { active: WHALE_PERSONA_ID, maxInjectChars: 6000, roles: [] });
  x.f.store.saveV2(A, { ...V2_DEFAULT, maxDraftsPerMinute: 4, minIntervalSeconds: 0 });
  x.f.store.saveV2Tooling(A, { ...DEFAULT_V2_TOOLING, tools: { ...DEFAULT_V2_TOOLING.tools, webSearch: true, webFetch: true } });
  const logs = async () => (await x.host.invoke('readAudit', x.event, { ticket: x.auth.ticket, offset: 0 })).logs.rows;
  async function runAuto() {
    await x.calibrate();
    const mention = x.mention('请查一条最新 AI 新闻，阅读报道后用中文概括。');
    x.recv(mention); x.recv(mention);
    await untilAuto(() => x.ready().length > 0 || x.wc.send === x.original, 'automatic final decision did not settle');
  }
  return { ...x, runAuto, calls, logs, pages, article };
}

for (const mode of ['probe', 'auto']) test(`${mode}: whale accepts a short Chinese digest or one fenced reply after a planned RSS page read without retry`, async t => {
  for (const answer of [whaleDigest, '```json\n' + JSON.stringify({ action: 'reply', text: whaleDigest }) + '\n```']) {
    const x = await whaleWebAnswerFixture(t, answer);
    if (mode === 'probe') {
      const result = await x.host.invoke('testAutoModel', x.event, x.auth);
      assert.deepEqual(result, { ok: true, replyReady: true, toolTrail: [
        { tool: 'web_search', status: 'found', source: 'public_rss', planned: true },
        { tool: 'web_fetch', status: 'read', source: 'public_https' }] });
      assert.deepEqual(x.frames, []); assert.equal(x.wc.send, x.original); assert.equal(x.wc.ipc.handlers.size, 0);
    } else {
      await x.runAuto();
      assert.equal(x.ready().length, 1, JSON.stringify((await x.status()).autoSummary));
      const [[id, , nonce]] = x.ready(); assert.equal(id, x.wc.id);
      const claim = x.wc.ipc.handlers.get(x.claimName), job = await claim(x.route(x.wc), { nonce });
      assert.equal(job.text, whaleDigest); assert.equal(job.groupId, TEST_GROUP);
      assert.equal(await claim(x.route(x.wc), { nonce }), null);
      x.ack(job.callbackId); x.echo(x.record(job.text, A, { msgId: job.msgId }));
      assert.equal((await x.status()).workbench.auto.sent, 1);
      await x.host.invoke('stopReception', x.event, x.auth);
    }
    assert.deepEqual(x.copies, []);
    assert.deepEqual(x.calls.map(c => c.tools?.map(tool => tool.function.name) ?? []), [['web_search'], [], ['web_fetch'], []]);
    assert.match(x.calls[0].messages[0].content, /蓝色大肥鱼/);
    assert.doesNotMatch(JSON.stringify(x.calls[1]), /蓝色大肥鱼|u_Fixture|9900009901|SYNTHETIC/);
    assert.equal(JSON.parse(x.calls[2].messages.at(-1).content).planned, true);
    assert.match(JSON.parse(x.calls[3].messages.at(-1).content).text, /OFFLINE_ARTICLE_ONLY/);
    assert.doesNotMatch(x.calls[0].messages[0].content, /网页阅读已完成/);
    assert.doesNotMatch(x.calls[2].messages[0].content, /网页阅读已完成/);
    const finalPrompt = x.calls[3].messages[0].content;
    assert.ok(finalPrompt.indexOf('网页阅读已完成') > finalPrompt.indexOf('蓝色大肥鱼'));
    assert.doesNotMatch(finalPrompt, /OFFLINE_ARTICLE_ONLY/);
    assert.equal(x.pages.length, 4); assert.equal(x.pages.filter(url => url === x.article).length, 1);
    const logs = await x.logs(), prefix = mode === 'probe' ? 'probe_' : '';
    const format = answer === whaleDigest ? 'web_final_plain' : 'web_final_fenced';
    assert.equal(logs.filter(r => r.operation === (mode === 'probe' ? 'probeModel' : 'autoModel') && r.code === format).length, 1);
    assert.equal(logs.filter(r => r.operation === prefix + 'web_query_plan' && r.status === 'ok').length, 1);
    assert.equal(logs.filter(r => r.operation === prefix + 'web_search' && r.code === 'found_public_rss').length, 1);
    assert.equal(logs.filter(r => r.operation === prefix + 'web_fetch' && r.code === 'read_public_https').length, 1);
    assert.doesNotMatch(JSON.stringify(logs), /中文摘要任务|蓝色大肥鱼|OFFLINE_ARTICLE_ONLY|AI 新闻|techcrunch|whale_fetch|SYNTHETIC/);
    // The planner counts as one of the four model requests; compatibility must not reset or bypass this shared budget.
    assert.equal((await x.host.invoke('testAutoModel', x.event, x.auth)).code, 'V2_DRAFT_BUDGET');
    assert.equal(x.calls.length, 4);
  }
});

test('malformed control objects, credentials and links are not interpreted as normal chat in any final reply path', async t => {
  for (const [stage, answer] of [
    ['none', '<think>内部推理</think>回答'], ['found', '{"action":"reply","text":"你好","target":"123456789"}'],
    ['failed', '工具调用：web_search'], ['found', whaleDigest + SECRET], ['none', 'https://example.com/'],
    ['read', whaleDigest + ' {"action":"ignore"}'],
    ['read', JSON.stringify({ action: 'reply', text: whaleDigest, target: '123456789' })],
    ['read', whaleDigest + SECRET], ['read', whaleDigest + ' https://example.com/']
  ]) {
    const x = await whaleWebAnswerFixture(t, answer, stage);
    await x.runAuto();
    assert.equal(x.ready().length, 0, stage); assert.deepEqual(x.copies, []);
    assert.equal((await x.status()).autoSummary.sent, 0);
    assert.equal(x.calls.length, stage === 'none' ? 1 : stage === 'found' ? 3 : 4);
    assert.equal(x.pages.length, stage === 'none' ? 0 : stage === 'found' ? 3 : 4);
    if (stage === 'failed' || stage === 'read') assert.equal(JSON.parse(x.calls[3].messages.at(-1).content).status, stage);
    const logs = await x.logs();
    assert.ok(!logs.some(r => ['autoDispatch', 'autoReply'].includes(r.operation)));
    assert.doesNotMatch(JSON.stringify(logs), /中文摘要任务|OFFLINE_ARTICLE_ONLY|AI 新闻|techcrunch|123456789|SYNTHETIC|example\.com/);
  }
});

// Reproduce the observed RSS-only final answer, as well as both shorter and longer paths.
for (const mode of ['auto', 'probe']) test(`${mode}: a natural-language final needs no JSON or page fetch`, async t => {
  for (const [stage, answer, steps] of [
    ['none', '收到', 1], ['found', '现有新闻摘要提到了一项新的模型评测。', 3],
    ['failed', '没能读到报道正文，我暂时无法核实。', 4]
  ]) {
    const x = await whaleWebAnswerFixture(t, answer, stage);
    if (mode === 'auto') {
      await x.runAuto();
      assert.equal(x.ready().length, 1, stage);
      const nonce = x.ready()[0][2], claim = x.wc.ipc.handlers.get(x.claimName);
      const job = await claim(x.route(x.wc), { nonce });
      assert.equal(job.text, answer); assert.equal(job.groupId, TEST_GROUP);
      assert.equal(await claim(x.route(x.wc), { nonce }), null);
      x.ack(job.callbackId); x.echo(x.record(answer, A, { msgId: job.msgId }));
      assert.equal((await x.status()).workbench.auto.sent, 1);
    } else {
      const result = await x.host.invoke('testAutoModel', x.event, x.auth);
      assert.equal(result.ok, true, result.code); assert.equal(result.replyReady, true);
      assert.deepEqual(x.frames, []); assert.equal(x.wc.ipc.handlers.size, 0);
      assert.equal(result.toolTrail.at(-1)?.status, { none: undefined, found: 'found', failed: 'failed' }[stage]);
    }
    assert.equal(x.calls.length, steps);
    assert.equal(x.pages.length, { none: 0, found: 3, failed: 4 }[stage]);
    assert.doesNotMatch(x.calls.at(-1).messages[0].content, /仅返回 JSON 对象|只返回一个 JSON 对象|网页阅读已完成/);
    const rows = await x.logs();
    const op = mode === 'auto' ? 'autoModel' : 'probeModel';
    assert.equal(rows.filter(r => r.operation === op && r.code === 'final_plain').length, 1);
    assert.equal(rows.filter(r => r.operation === 'autoDispatch').length, mode === 'auto' ? 1 : 0);
    assert.ok(!rows.some(r => r.code === 'V2_DECISION_INVALID'));
    assert.ok(!JSON.stringify(rows).includes(answer));
  }
});

test('manual review accepts plain chat without granting automatic delivery or hiding an old preview control', async t => {
  const x = receptionFixture(t, async () => textReply('普通草稿可以直接返回。'));
  const round = await openToolRound(x);
  const draft = await round.approve();
  assert.equal(draft.workbench.phase, 'draft_ready');
  assert.equal(draft.workbench.draft, '普通草稿可以直接返回。');
  assert.ok(!x.frames.some(f => f[1] === 'longhun-next:auto-ready'));
});

test('continuous auto host and Pi keep serving after three replies while preserving the per-minute budget and stop control', async t => {
  let calls = 0;
  const x = await autoFixture(t, async () => { calls++; return textReply('第' + calls + '条合成回答'); });
  x.configure();
  x.f.store.saveV2(A, { ...V2_DEFAULT, minIntervalSeconds: 0, maxDraftsPerMinute: 4 });
  await x.calibrate();
  for (let i = 1; i <= 4; i++) {
    const mention = x.mention('第' + i + '条测试');
    x.recv(mention); x.recv(mention);
    await untilAuto(() => x.ready().length === i, 'expected exactly one claim for mention ' + i);
    const nonce = x.ready().at(-1)[2];
    const claim = x.wc.ipc.handlers.get(x.claimName);
    const job = await claim(x.route(x.wc), { nonce });
    assert.equal(job.groupId, TEST_GROUP); assert.equal(job.text, '第' + i + '条合成回答');
    assert.equal(await claim(x.route(x.wc), { nonce }), null);
    x.ack(job.callbackId); x.echo(x.record(job.text, A, { msgId: job.msgId }));
    const { workbench } = await x.status();
    assert.equal(workbench.phase, 'waiting'); assert.equal(workbench.auto.sent, i);
    assert.equal(workbench.until, undefined); assert.equal(workbench.auto.limit, undefined);
  }
  x.recv(x.mention('该条触发的是请求频率保护，不是累计回复上限'));
  await new Promise(resolve => setImmediate(resolve));
  const { workbench } = await x.status();
  assert.equal(workbench.phase, 'waiting'); assert.equal(workbench.auto.lastCode, 'cooldown');
  assert.equal(workbench.auto.skipped, 1); assert.equal(calls, 4);
  assert.equal(workbench.auto.detailCode, 'V2_DRAFT_BUDGET');
  const stopped = await x.host.invoke('stopReception', x.event, x.auth);
  assert.equal(stopped.workbench.phase, 'idle');
  assert.deepEqual(stopped.autoSummary, { sent: 4, skipped: 1, lastCode: 'stopped' });
  assert.equal(x.wc.send, x.original); assert.equal(x.wc.ipc.handlers.size, 0);
  x.recv(x.mention('停止后不能回复')); await new Promise(resolve => setImmediate(resolve));
  assert.equal(x.ready().length, 4); assert.equal(calls, 4);
});

const autoExtended = { options:{ queue:true, memory:true, tools:true } };
const waitTurn = () => new Promise(resolve=>setImmediate(resolve));
function enableExtended(x, flags) {
  x.configure();
  x.f.store.saveV2(A,{...V2_DEFAULT,minIntervalSeconds:0,maxDraftsPerMinute:12});
  x.f.store.saveMemoryPolicy(A,{...DEFAULT_MEMORY_POLICY,enabled:true});
  x.f.store.saveV2Tooling(A,{...DEFAULT_V2_TOOLING,tools:{...DEFAULT_V2_TOOLING.tools,...flags}});
}
async function nextClaim(x, n) {
  await untilAuto(()=>x.ready().length>=n,'missing synthetic send invitation '+n);
  const job = await x.wc.ipc.handlers.get(x.claimName)(x.route(x.wc),{nonce:x.ready()[n-1][2]});
  assert.ok(job); return job;
}
const archiveView = (x,scopeId=null) => x.host.invoke('viewMemory',x.event,{ticket:x.auth.ticket,archive:'auto',scopeId});

async function groupFixture(t, onModel) {
  const model = [], calls = [], prompts = [];
  const fake = { approve: true, context: '露营时更喜欢蓝鹭亭', pending: false, status: 200,
    ready: { app: 'everything-memory', demo: false, deployment: { kind: 'vps' } } };
  function everythingRequest(options, receive) {
    const req = new EventEmitter();
    req.end = raw => {
      const { path, signal, hostname, port, method, agent } = options;
      calls.push({ path, signal, hostname, port, agent, method, body: raw ? JSON.parse(raw.toString()) : undefined });
      const data = path === '/api/status' ? fake.ready : path === '/api/longhun/recall' ? { context: fake.context }
        : { status: 'pending', id: 2, duplicate: false };
      const res = Readable.from([Buffer.from(JSON.stringify(data))]);
      const reply = () => receive(Object.assign(res, { statusCode: path === '/api/status' ? 200 : fake.status, complete: true,
        headers: { 'content-type': 'application/json', 'x-everything-replica': fake.pending ? 'pending' : 'synced' } }));
      if (fake.hold) fake.hold.push(reply);
      else queueMicrotask(reply);
    };
    return req;
  }
  const x = await autoFixture(t, async (_, req) => {
    model.push(JSON.parse(req.body));
    onModel?.(fake);
    return textReply('蓝鹭亭见，带好帐篷');
  }, undefined, { everythingRequest, confirmEverything: async (owner, message, detail) => {
    prompts.push({ owner, message, detail }); return fake.approve;
  } });
  const start = (patch = {}) => x.host.invoke('startLiveReception', x.event,
    { ...x.auth, groupId: TEST_GROUP, groupSummary: 'only', includeKeywords: false, ...patch });
  return { ...x, startLive: start, calls, fake, prompts, model };
}

test('group intake requires one native consent and calibration, never sends or consults a model', async t => {
  const x = await groupFixture(t);
  assert.equal((await x.status()).configured, false);
  assert.equal((await x.startLive({ confirm:false })).ok, false);
  assert.equal((await x.startLive({ groupId:'123456789' })).ok, false);
  assert.equal((await x.startLive({ includeKeywords:true })).ok, false);
  assert.equal((await x.startLive({ groupSummary:'invalid' })).ok, false);
  assert.equal(x.prompts.length, 0);
  x.fake.approve = false;
  assert.equal((await x.startLive()).code, 'EVERYTHING_CANCELLED');
  x.fake.approve = true; x.fake.pending = true;
  const armed = await x.startLive();
  assert.equal(armed.ok, true, armed.code);
  assert.equal(x.prompts.at(-1).owner, x.event.sender);
  assert.match(x.prompts.at(-1).detail, /未 @.*未回复/);
  x.recv(x.record('before calibration'));
  x.echo(x.record(armed.workbench.calibration, A));
  assert.equal((await x.status()).workbench.phase, 'waiting');
  x.recv(x.record('wrong route'), x.other);
  for (const r of [
    x.record('self', A), x.record('bad destination', B, { peerUid:'123456789' }),
    x.record('private', B, { chatType:1 }), x.record('old', B, { msgTime:Date.now()-30000 }),
    x.record('bot', B, { isBot:true }), x.record('fake', B, { isSimulated:true }),
    x.record('test', B, { isTest:true }), x.record('mixed', B, { elements: [
      { elementType:1, textElement:{content:'image'}, picElement:{} }] }),
    x.record('龙魂测试-123456abcdef'), x.record('绑定 X0001-ABC00'), x.mention(''),
    x.record('验证码：123456'), x.record('token = X00001'), x.record('X'.repeat(1501))
  ]) x.recv(r);
  const msg = x.record('周末考虑一起露营');
  x.recv(msg);
  x.push('onRecvMsg', { msgList:[msg] });
  x.push('onMsgInfoListUpdate', { msgList:[x.record('old edit')] });
  x.recv(x.mention('出门带好水壶'));
  await waitTurn();
  assert.equal(x.calls.length, 4);
  for (const call of x.calls) {
    assert.equal(call.hostname, '127.0.0.1'); assert.equal(call.port, 18428); assert.equal(call.agent, false);
    assert.equal(call.method, call.body ? 'POST':'GET');
    assert.equal(call.path, call.body ? '/api/longhun/ingest':'/api/status');
  }
  const [a, b] = x.calls.filter(c => c.body).map(c => c.body);
  const digest = (...parts) => sha(JSON.stringify(parts));
  const account = digest('longhun:v1:account', A), group = digest('longhun:v1:group', account, TEST_GROUP);
  const speaker = digest('longhun:v1:speaker', group, B), event_id = digest('longhun:v1:event', speaker, msg.msgId);
  assert.deepEqual(a, { account, group, speaker, event_id, text:'周末考虑一起露营' });
  assert.equal(b.speaker, speaker); assert.notEqual(b.event_id, event_id); assert.equal(b.text,'出门带好水壶');
  const wb = (await x.status()).workbench;
  assert.equal(wb.phase, 'waiting'); assert.equal(wb.groupSummary.mode, 'only');
  assert.equal(wb.groupSummary.accepted, 2); assert.equal(wb.groupSummary.replicaPending, 2);
  assert.doesNotMatch(JSON.stringify(wb), /露营|水壶|u_Fixture/);
  assert.equal(x.model.length, 0); assert.equal(x.ready().length, 0);
  assert.equal(x.f.decrypts.length, 0);
  x.wc.emit('did-start-navigation');
  assert.equal((await x.status()).workbench.phase, 'idle');
  x.recv(x.record('closed')); await waitTurn();
  assert.equal(x.calls.length, 4);
});

test('group intake checks active VPS, surfaces refusal, bounds backlog and cancels on account change', async t => {
  const x = await groupFixture(t);
  const armed = await x.startLive();
  x.echo(x.record(armed.workbench.calibration, A));
  x.fake.ready.demo = true;
  x.recv(x.record('local demo')); await waitTurn();
  assert.deepEqual(x.calls.map(c=>c.path), ['/api/status']);
  assert.equal((await x.status()).workbench.groupSummary.last, 'offline');
  x.fake.ready.demo = false; x.fake.status = 403;
  x.recv(x.record('denied')); await waitTurn();
  assert.equal((await x.status()).workbench.groupSummary.last, 'rejected');
  x.fake.status = 200; x.fake.hold = [];
  for (let i=0; i<70; i++) x.recv(x.record('queue ' + i));
  await waitTurn();
  const stats = (await x.status()).workbench.groupSummary;
  assert.equal(stats.queued, 64); assert.equal(stats.dropped, 6);
  assert.equal(x.fake.hold.length, 3);
  const before = x.calls.length;
  x.host.login(B);
  for (const release of x.fake.hold) release();
  await waitTurn();
  assert.ok(x.calls.slice(-3).every(c => c.signal.aborted));
  assert.equal(x.calls.length, before); assert.equal((await x.status()).workbench.phase, 'idle');
});

test('group intake does not depend on automatic replies and permits scoped recall for actual mentions alone', async t => {
  const x = await groupFixture(t);
  enableExtended(x, {});
  await x.calibrate({ groupSummary:'also', options:{ queue:false, memory:true, tools:false } });
  x.recv(x.record('普通文字也可以入库')); await waitTurn();
  assert.equal(x.model.length, 0); assert.equal(x.ready().length, 0);
  assert.equal(x.calls.filter(c=>c.body).length, 1);
  x.recv(x.mention('周末露营去哪儿'));
  const job = await nextClaim(x, 1);
  const sent = x.calls.filter(c=>c.body);
  assert.deepEqual(sent.map(c=>c.path), ['/api/longhun/ingest', '/api/longhun/ingest','/api/longhun/recall','/api/longhun/recall']);
  const { account, group, speaker } = sent[1].body;
  for (const r of sent.slice(2)) assert.deepEqual(r.body, {account, group, speaker, query:'周末露营去哪儿'});
  const { messages } = x.model[0];
  assert.deepEqual(messages.map(m=>m.role), ['system','user','user']);
  assert.match(messages[1].content, /蓝鹭亭/);
  assert.doesNotMatch(messages[0].content + messages[2].content, /蓝鹭亭/);
  x.ack(job.callbackId); x.echo(x.record(job.text, A, { msgId: job.msgId }));
  await waitTurn();
  assert.doesNotMatch(JSON.stringify((await archiveView(x)).view), /蓝鹭亭|帐篷/);
  assert.equal(x.calls.filter(c=>c.body).length, 4);
});

test('group recall revoked during model request suppresses the reply', async t => {
  const x = await groupFixture(t, fake => { fake.context = ''; });
  enableExtended(x, {});
  await x.calibrate({ groupSummary:'also', options:{ queue:false, memory:true, tools:false } });
  x.recv(x.mention('周末露营去哪儿'));
  await untilAuto(() => x.calls.filter(c=>c.path==='/api/longhun/recall').length===2);
  await waitTurn();
  assert.equal(x.ready().length, 0);
  assert.doesNotMatch(JSON.stringify((await archiveView(x)).view), /蓝鹭亭|帐篷/);
});

async function everythingFixture(t, onModel) {
  const model = [], reads = [], prompts = [];
  const note = { id: 42, version: 1, actor: 'owner', source: '龙魂共享', kind: 'note',
    is_current: true, text: '露营集合点在蓝鹭亭', history: [{ text: 'SHOULD_NOT_REACH_PI', is_current: false }] };
  function everythingRequest(options, receive) {
    const req = new EventEmitter();
    req.end = body => {
      reads.push({ host: options.hostname, port: options.port, method: options.method, path: options.path, body });
      const data = options.path === '/api/status'
        ? { app: 'everything-memory', demo: false, deployment: { kind: 'vps', ha: { role: 'primary', lease_valid: true } } }
        : { record: note, contradicts: [], uncertain: [], supports: [{ text: 'SHOULD_NOT_REACH_PI' }] };
      const res = Readable.from([Buffer.from(JSON.stringify(data))]);
      queueMicrotask(() => receive(Object.assign(res, { statusCode: 200, complete: true,
        headers: { 'content-type': 'application/json' } })));
    };
    return req;
  }
  const x = await autoFixture(t, async (_, req) => {
    model.push(JSON.parse(req.body));
    onModel?.(note);
    return textReply(req.body.includes('蓝鹭亭') ? '蓝鹭亭见，带好帐篷' : '收到这轮消息了');
  }, undefined, { everythingRequest, confirmEverything: async (owner, message, detail) => {
    prompts.push({ owner, message, detail }); return true;
  } });
  enableExtended(x, { getMessageDetail: true });
  const { createMemoryStore } = await import('../src/memory-store.js');
  const store = createMemoryStore({ location: x.f.store.autoMemoryLocation, getAccess: x.f.store.readAccess, automatic: true });
  const scope = store.scopeOf(A, TEST_GROUP, B);
  try { store.commit(scope, { eventId: '99887', reply: { u: '先前的问题', a: '先前的答复' } }); }
  finally { store.close(); }
  const grant = { ...x.auth, archive: 'auto', scopeId: scope.id, action: 'pin', id: note.id };
  const manage = patch => x.host.invoke('everythingMemory', x.event, { ...grant, ...patch });
  assert.equal((await manage({ confirm: false })).code, 'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await manage({ archive: 'forged' })).code, 'MEMORY_SCOPE_DENIED');
  assert.equal(reads.length, 0);
  const pin = await manage({});
  assert.equal(pin.ok, true, pin.code);
  assert.equal(prompts.length, 1);
  assert.equal(prompts[0].owner, x.event.sender);
  assert.match(prompts[0].detail, /露营集合点在蓝鹭亭/);
  const checkReads = count => {
    assert.deepEqual(reads.splice(0), Array.from({ length: count }, () => ['/api/status', '/api/memories/42?projection=longhun'])
      .flat().map(path => ({ host: '127.0.0.1', port: 18428, method: 'GET', path, body: undefined })));
  };
  checkReads(2); // Checked again after native confirmation.
  async function turn(message) {
    const count = x.ready().length;
    x.recv(message);
    const job = await nextClaim(x, count + 1);
    x.ack(job.callbackId);
    x.echo(x.record(job.text, A, { msgId: job.msgId }));
    await waitTurn();
    assert.equal((await x.status()).workbench.phase, 'waiting');
    return model.at(-1);
  }
  return { x, note, turn, checkReads, manage, scopeId: scope.id };
}

test('Everything pins are scoped to real mentions and enter only user memory, with no archived echo', async t => {
  const { x, note, turn, checkReads, manage, scopeId } = await everythingFixture(t);
  const options = { queue: false, tools: false, memory: true, ordinary: true };
  await x.calibrate({ options });
  const question = '露营集合点在哪儿';
  const request = await turn(x.mention(question));
  checkReads(2);
  assert.equal(request.tools, undefined);
  assert.deepEqual(request.messages.map(m => m.role), ['system', 'user', 'user']);
  assert.match(request.messages[1].content, /^\[以下是当前发言者获准的记忆资料/);
  const data = JSON.parse(request.messages[1].content.split('\n')[1]);
  assert.deepEqual(data.facts, [{ key: 'Everything 群资料', value: note.text, shared: true }]);
  assert.match(request.messages[2].content, /露营集合点在哪儿/);
  assert.doesNotMatch(request.messages[0].content + request.messages[2].content, /蓝鹭亭/);
  assert.doesNotMatch(JSON.stringify(request), /SHOULD_NOT_REACH_PI|u_Fixture|龙魂共享/);
  const stored = (await archiveView(x, scopeId)).view.selected;
  assert.equal(stored.episodeCount, 1);
  assert.equal(stored.pins.length, 1);
  assert.doesNotMatch(JSON.stringify(stored), /蓝鹭亭|帐篷/);
  const audit = (await x.host.invoke('readAudit', x.event, { ticket: x.auth.ticket, offset: 0 })).logs.rows;
  assert.ok(audit.some(row => row.operation === 'autoReply' && row.status === 'ok'));
  assert.ok(!audit.some(row => row.operation === 'autoMemory'));
  assert.doesNotMatch(JSON.stringify(audit), /蓝鹭亭|帐篷/);

  for (const message of [x.record(question), x.mention(question, { senderUid: 'u_Different_Speaker' })]) {
    assert.doesNotMatch(JSON.stringify(await turn(message)), /蓝鹭亭|帐篷|Everything 群资料/);
    checkReads(0);
  }
  assert.doesNotMatch(JSON.stringify(await turn(x.mention('今天晚饭吃什么'))), /蓝鹭亭|帐篷|Everything 群资料/);
  checkReads(1);
  note.version++;
  note.text = '露营集合点改在竹影桥';
  assert.doesNotMatch(JSON.stringify(await turn(x.mention(question))), /蓝鹭亭|竹影桥|帐篷|Everything 群资料/);
  checkReads(1);
  assert.equal((await manage({ action: 'unpin' })).ok, true);
  assert.deepEqual((await archiveView(x, scopeId)).view.selected.pins, []);
  await x.calibrate({ options });
  assert.doesNotMatch(JSON.stringify(await turn(x.mention(question))), /蓝鹭亭|竹影桥|帐篷|Everything 群资料/);
  checkReads(0);
});

test('Everything suppresses a response if the grant changes during generation and keeps receiving', async t => {
  const { x, turn, checkReads } = await everythingFixture(t, note => { note.version++; });
  await x.calibrate({ options: { queue: false, tools: false, memory: true } });
  x.recv(x.mention('露营集合点在哪里'));
  for (let i = 0; i < 50 && (await x.status()).workbench.phase !== 'waiting'; i++) await waitTurn();
  const { workbench } = await x.status();
  assert.equal(workbench.phase, 'waiting');
  assert.equal(workbench.auto.lastCode, 'shared_note_changed');
  assert.equal(x.ready().length, 0);
  checkReads(2);
  const next = await turn(x.mention('露营集合点什么时候出发'));
  assert.doesNotMatch(JSON.stringify(next), /蓝鹭亭/);
  checkReads(1);
});

test('Everything never fetches pinned notes when memory is off or a tool is available', async t => {
  const { x, turn, checkReads } = await everythingFixture(t);
  for (const options of [{ memory: false, tools: false }, { memory: true, tools: true }]) {
    await x.calibrate({ options: { queue: false, ...options } });
    const request = await turn(x.mention('露营集合点在哪儿'));
    assert.deepEqual((request.tools ?? []).map(t => t.function.name), options.tools ? ['qq_get_message_detail'] : []);
    assert.doesNotMatch(JSON.stringify(request), /蓝鹭亭|Everything 群资料/);
    checkReads(0);
    await x.host.invoke('stopReception', x.event, x.auth);
  }
});

test('automatic archive requires a grant and current policy; rejects untrusted options and library switches',async t=>{
  const x=await autoFixture(t); x.configure();
  assert.equal((await x.start(autoExtended)).code,'MEMORY_POLICY_OFF');
  assert.equal((await x.start({options:{...autoExtended.options,private:true}})).code,'V2_TOOLING_INVALID');
  assert.equal((await x.host.invoke('viewMemory',x.event,{ticket:x.auth.ticket,archive:'unknown',scopeId:null})).code,'MEMORY_SCOPE_DENIED');
  assert.equal(x.f.decrypts.length,0); assert.equal(x.ready().length,0);
});

test('Pi uses only confirmed auto turns, segregates senders/manual/UID and reports real provider usage',async t=>{
  const requests=[];
  const x=await autoFixture(t,async(_,req)=>{
    const body=JSON.parse(req.body); requests.push(body);
    if(requests.length===2 || requests.length===4) return toolReply('qq_get_my_recent_messages',{limit:3});
    return Response.json({usage:{prompt_tokens:19,completion_tokens:5},choices:[{finish_reason:'stop',message:{role:'assistant',content:'答复样本'+requests.length}}]});
  });
  enableExtended(x,{ownDrafts:true,observedRecent:true,observedActivity:true,observedUnread:true,localAck:true,getMessageDetail:true,reportFeedback:true,waitMessages:true});
  await x.calibrate(autoExtended); x.recv(x.mention('海蓝色偏好'));
  const first=await nextClaim(x,1);
  assert.deepEqual(requests[0].tools.map(t=>t.function.name).sort(),['qq_get_active_members','qq_get_message_detail','qq_get_my_recent_messages','qq_get_recent_messages','qq_report_feedback','qq_wait_for_messages']);
  x.ack(first.callbackId); await waitTurn(); assert.deepEqual((await archiveView(x)).view.scopes,[]);
  x.recv(x.mention('还记得上一条吗')); await waitTurn(); assert.equal(requests.length,1);
  x.echo(x.record(first.text,A,{msgId:first.msgId}));
  const second=await nextClaim(x,2);
  const id=(await archiveView(x)).view.scopes[0].id;
  assert.equal((await archiveView(x,id)).view.selected.episodeCount,1);
  assert.match(JSON.stringify(requests[1].messages),/海蓝色偏好/);
  assert.deepEqual(JSON.parse(requests[2].messages.at(-1).content),{status:'observed',scope:'confirmed_auto',nativeQQ:false,turns:[{reply:'答复样本1'}]});
  assert.deepEqual((await x.host.invoke('viewMemory',x.event,{ticket:x.auth.ticket,scopeId:null})).view.scopes,[]);
  x.ack(second.callbackId); x.echo(x.record(second.text,A,{msgId:second.msgId})); await waitTurn();
  x.recv(x.mention('我是另一个发言者',{senderUid:'u_Different_Speaker'}));
  const third=await nextClaim(x,3);
  assert.doesNotMatch(JSON.stringify(requests.slice(3)),/海蓝色偏好|答复样本1|还记得上一条吗/);
  assert.deepEqual(JSON.parse(requests[4].messages.at(-1).content).turns,[]);
  const {metrics}= (await x.status()).workbench;
  assert.equal(metrics.requests,5); assert.equal(metrics.reported,3); assert.equal(metrics.total,72); assert.equal(metrics.failed,0);
  x.ack(third.callbackId,3); await waitTurn(); assert.equal((await archiveView(x)).view.scopes.length,1);
  const log=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  assert.equal(log.filter(r=>r.operation==='autoMemory' && r.status==='ok').length,2);
  assert.doesNotMatch(JSON.stringify(log),/海蓝色|答复样本|u_Different|SYNTHETIC/);
  x.host.login(B); assert.equal((await archiveView(x,id)).code,'CONNECTION_SESSION_CHANGED');
  const ticket=(await x.status()).ticket;
  assert.equal((await x.host.invoke('viewMemory',x.event,{ticket,scopeId:id,archive:'auto'})).code,'MEMORY_SCOPE_DENIED');
});

test('auto memory candidates await both delivery proofs and explicit approval; deletion does not cross archives', async t=>{
  let calls=0;
  const x=await autoFixture(t,async()=>++calls===1 ? toolReply('qq_memory_append',{key:'颜色',value:'湖蓝色'}) : textReply('已提议，等确认。'));
  enableExtended(x,{memoryAppend:true}); await x.calibrate(autoExtended); x.recv(x.mention('请记住我喜欢的颜色'));
  const job=await nextClaim(x,1); x.echo(x.record(job.text,A,{msgId:job.msgId})); await waitTurn();
  assert.deepEqual((await archiveView(x)).view.scopes,[]);
  x.ack(job.callbackId); await waitTurn();
  const scopeId=(await archiveView(x)).view.scopes[0].id, args={...x.auth,scopeId,archive:'auto'};
  const entry=(await archiveView(x,scopeId)).view.selected;
  assert.equal(entry.episodeCount,0); assert.deepEqual(entry.facts,[]); assert.equal(entry.pending[0].value,'湖蓝色');
  const decision={...args,candidateId:entry.pending[0].id,decision:'approve'};
  assert.equal((await x.host.invoke('reviewMemory',x.event,{...decision,confirm:false})).code,'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await x.host.invoke('reviewMemory',x.event,decision)).ok,true);
  assert.equal((await archiveView(x,scopeId)).view.selected.facts[0].value,'湖蓝色');
  assert.equal((await x.host.invoke('setMemorySharing',x.event,{...args,groups:[]})).code,'MEMORY_SHARING_INVALID');
  assert.equal((await x.host.invoke('eraseMemory',x.event,{...x.auth,scopeId})).code,'MEMORY_SCOPE_DENIED');
  assert.equal((await x.host.invoke('eraseMemory',x.event,args)).ok,true);
  assert.deepEqual((await archiveView(x)).view.scopes,[]);
});

test('a provider secret cannot be sent in chat text or tool message detail',async t=>{
  const calls=[]; const x=await autoFixture(t,async(_,req)=>{
    calls.push(req.body); return calls.length===1 ? toolReply('qq_get_message_detail',{}) : textReply('已处理');
  });
  enableExtended(x,{getMessageDetail:true}); await x.calibrate(autoExtended);
  x.recv(x.mention('这是一条合成示例 '+SECRET)); await nextClaim(x,1);
  assert.equal(calls.length,2); assert.ok(calls.every(str=>!str.includes(SECRET)));
});

test('Pi can merge one real same-user follow-up but not an unrelated speaker, keyword or duplicate',async t=>{
  const requests=[];
  const x=await autoFixture(t,async(_,req)=>{
    requests.push(JSON.parse(req.body));
    return requests.length===1 ? toolReply('qq_wait_for_messages',{seconds:3}) : textReply('合并回复');
  });
  enableExtended(x,{waitMessages:true}); await x.calibrate(autoExtended);
  x.recv(x.mention('我分两次说'));
  await untilAuto(()=>requests.length===1,'no initial turn');
  x.recv(x.record('不带提及的文字')); x.recv(x.mention('不同发言者',{senderUid:'u_Other_Fixture'}));
  const continued=x.mention('这是第二条'); x.recv(continued); x.recv(continued);
  const job=await nextClaim(x,1);
  assert.deepEqual(JSON.parse(requests[1].messages.at(-1).content),{status:'message_arrived',text:'这是第二条'});
  assert.doesNotMatch(JSON.stringify(requests[1]),/不同发言者|不带提及的文字/);
  assert.equal((await x.status()).workbench.auto.queued,1);
  x.ack(job.callbackId); x.echo(x.record(job.text,A,{msgId:job.msgId})); await nextClaim(x,2);
  assert.match(JSON.stringify(requests[2].messages),/不同发言者/); assert.equal((await x.status()).workbench.auto.queued,0);
  assert.deepEqual((await archiveView(x)).view.scopes,[]);
});

test('approved WAV inventory is one-turn, header-only, non-sendable and not written to the memory or audit',async t=>{
  const calls=[];
  const x=receptionFixture(t,async(_,req)=>{
    calls.push(JSON.parse(req.body));
    return calls.length===1?toolReply('qq_list_voices',{}):textReply('有一条一秒的素材。');
  });
  x.f.store.saveMemoryPolicy(A,{...DEFAULT_MEMORY_POLICY,enabled:true});
  const {workbench,options}=await openToolRound(x,{tools:{memoryQuery:true,ownDrafts:true}},' 呼叫 请列出可选的语音');
  const header=Buffer.from('52494646a43e000057415645666d74201000000001000100401f0000803e00000200100064617461803e0000','hex');
  const picked={name:'晚安样例.wav',size:16044,header:new Uint8Array(header)};
  const apply=selectedVoices=>x.host.invoke('draftReception',x.event,{...options,reviewId:workbench.reviewId,allowModel:true,selectedVoices});
  for(const data of [[],[picked,picked],[{...picked,name:'..\\secret.wav'}],[{...picked,size:4}],[{...picked,header:new Uint8Array(45)}],
    [{...picked,header:new Uint8Array(44)}],[{...picked,name:'sk-example.wav'}],[{...picked,extra:'value'}]]) {
    assert.equal((await apply(data)).code,'VOICE_CATALOG_INVALID');
  }
  assert.equal(calls.length,0);
  const result=await apply([picked]); assert.equal(result.workbench?.phase,'draft_ready',JSON.stringify(result));
  assert.equal(calls.length,2); assert.deepEqual(calls[0].tools.map(t=>t.function.name),['qq_list_voices']);
  assert.doesNotMatch(JSON.stringify(calls[0]),/晚安样例/);
  const receipt=JSON.parse(calls[1].messages.at(-1).content);
  assert.deepEqual(receipt.voices,[{name:'晚安样例.wav',durationMs:1000,format:'wav_pcm16',bytes:16044}]);
  assert.equal(receipt.sendAvailable,false); assert.doesNotMatch(JSON.stringify(receipt),/header|base64|path/);
  assert.equal(fs.existsSync(x.f.store.memoryLocation(A)),false);
  const log=(await x.host.invoke('readAudit',x.event,{ticket:options.ticket,offset:0})).logs.rows;
  assert.ok(log.some(r=>r.operation==='qq_list_voices' && r.code==='listed'));
  assert.doesNotMatch(JSON.stringify(log),/晚安样例/);
});

test('ordinary text is a separate per-run permission, respecting local-only policy and strict input types',async t=>{
  const x=await autoFixture(t); x.configure();
  const opts={queue:false,memory:false,tools:false,ordinary:true};
  x.f.store.saveV2(A,{...V2_DEFAULT,unaddressed:'listen'});
  assert.equal((await x.start({options:opts})).code,'AUTO_ORDINARY_BLOCKED');
  assert.equal((await x.start({options:{...opts,ordinary:'true'}})).code,'V2_TOOLING_INVALID');
  await x.calibrate({options:{...opts,ordinary:false}});
  x.recv(x.record('没有明确许可')); await waitTurn();
  assert.equal((await x.status()).workbench.metrics.requests,0);
  assert.equal(x.ready().length,0);
});

test('ordinary text reaches Pi only on opt-in: silent ignore continues, reply needs both receipts, mentions retain tools',async t=>{
  const requests=[];
  const x=await autoFixture(t,async(_,req)=>{
    requests.push(JSON.parse(req.body));
    return textReply(['【旁听】','小鲸鱼在呢','这次是明确呼叫'][requests.length-1]);
  });
  enableExtended(x,{webSearch:true,webReadLink:true,getMessageDetail:true,waitMessages:true,memoryAppend:true});
  await x.calibrate({options:{...autoExtended.options,ordinary:true}});
  x.recv(x.record('自己的文字',A)); x.recv(x.record('另一个群',B,{peerUid:'87654321'}));
  x.recv(x.record('转发',B,{elements:[{elementType:1,textElement:{content:'x'},arkElement:{}}]}));
  x.recv(x.record('发给别人',B,{elements:[{elementType:1,textElement:{content:'昵称',atType:2,atNtUid:'u_NotOurRobot'}}]}));
  x.recv(x.record('龙魂校准-012345abcdef')); x.recv(x.record('密码=不是真实的密码')); x.recv(x.record('@其他人 问一下'));
  x.recv(x.record('  ')); x.recv(x.record('这条过期了',B,{msgTime:1}));
  await waitTurn(); assert.equal(requests.length,0);
  const ordinary=x.record('我下楼拿个快递'); x.recv(ordinary); x.recv(ordinary);
  await untilAuto(()=>requests.length===1,'ordinary message did not reach Pi'); await waitTurn();
  let b=(await x.status()).workbench;
  assert.equal(b.phase,'waiting'); assert.equal(b.auto.lastCode,'ordinary_ignore');
  assert.deepEqual(b.auto.ordinary,{received:1,ignored:1,sent:0});
  assert.equal(b.auto.skipped,0); assert.equal(x.ready().length,0);
  assert.deepEqual((await archiveView(x)).view.scopes,[]);
  assert.equal(requests[0].tools,undefined);
  assert.match(requests[0].messages[0].content,/没有 @ 你.*|没有 @ 你的/);
  assert.match(requests[0].messages[0].content,/【旁听】/);
  assert.doesNotMatch(requests[0].messages[0].content,/有人真实 @ 你/);
  assert.match(requests[0].messages.at(-1).content,/我下楼拿个快递/);
  x.recv(x.record('小鲸鱼在吗')); const job=await nextClaim(x,1);
  assert.equal(job.text,'小鲸鱼在呢'); assert.equal(requests[1].tools,undefined);
  x.ack(job.callbackId); await waitTurn(); assert.equal((await x.status()).workbench.auto.ordinary.sent,0);
  x.echo(x.record(job.text,A,{msgId:job.msgId})); await waitTurn();
  b=(await x.status()).workbench; assert.deepEqual(b.auto.ordinary,{received:2,ignored:1,sent:1});
  assert.equal((await archiveView(x)).view.scopes.length,1);
  x.recv(x.mention('这次叫你')); await nextClaim(x,2);
  assert.ok(requests[2].tools.some(t=>t.function.name==='web_search'));
  assert.match(JSON.stringify(requests[2]),/小鲸鱼在吗/); assert.doesNotMatch(JSON.stringify(requests[2]),/我下楼拿个快递/);
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  assert.ok(logs.some(r=>r.operation==='autoDecision' && r.code==='ignore'));
  assert.ok(logs.some(r=>r.operation==='autoRun' && r.code.endsWith('_plain')));
  assert.doesNotMatch(JSON.stringify(logs),/小鲸鱼在吗|我下楼拿个快递|密码=|u_Fixture/);
});

test('malformed ordinary silence never posts control text or shuts down later explicit mentions',async t=>{
  let calls=0; const x=await autoFixture(t,async()=>textReply(++calls===1?'【旁听】暂时不发言':'收到啦'));
  enableExtended(x,{}); await x.calibrate({options:{queue:true,tools:false,memory:false,ordinary:true}});
  x.recv(x.record('第一条普通聊天')); await untilAuto(()=>calls===1,'missing ordinary'); await waitTurn();
  assert.equal((await x.status()).workbench.auto.lastCode,'ordinary_invalid');
  assert.equal(x.ready().length,0); x.recv(x.mention('')); assert.equal((await nextClaim(x,1)).text,'收到啦');
});

const ordinarySearchGrant = {options:{...autoExtended.options,ordinary:true,ordinaryWeb:true}};
test('unmentioned AI news can use Pi search -> isolated query planner -> RSS -> web_fetch and deliver only the summary',async t=>{
  const x=await whaleWebAnswerFixture(t,whaleDigest);
  x.f.store.saveMemoryPolicy(A,{...DEFAULT_MEMORY_POLICY,enabled:true});
  x.f.store.saveV2Tooling(A,{...DEFAULT_V2_TOOLING,tools:{...DEFAULT_V2_TOOLING.tools,webSearch:true,webFetch:true,webReadLink:true,
    memoryAppend:true, memoryQuery:true, getMessageDetail:true, waitMessages:true,reportFeedback:true}});
  await x.calibrate(ordinarySearchGrant);
  const incoming=x.record('最近AI界有没有什么大事情发生？'); x.recv(incoming); x.recv(incoming);
  const job=await nextClaim(x,1);
  assert.equal(job.text,whaleDigest); assert.equal(x.calls.length,4);
  assert.deepEqual(x.calls.map(c=>c.tools?.map(t=>t.function.name)??[]),[['web_search'],[],['web_fetch'],[]]);
  assert.match(x.calls[0].messages[0].content,/本轮可用 web_search/);
  assert.doesNotMatch(x.calls[0].messages[0].content,/本轮无工具|有人真实 @ 你/);
  assert.match(x.calls[3].messages[0].content,/网页阅读已完成/);
  assert.equal(x.pages.filter(url=>url===x.article).length,1);
  const {workbench}=await x.status(); assert.equal(workbench.auto.ordinary.received,1);
  assert.deepEqual(workbench.toolTrail.map(t=>t.tool),['web_search','web_fetch']);
  x.ack(job.callbackId); x.echo(x.record(job.text,A,{msgId:job.msgId})); await waitTurn();
  assert.equal((await x.status()).workbench.auto.ordinary.sent,1);
  assert.deepEqual((await archiveView(x)).view.scopes,[]);
  const logs=await x.logs();
  for (const [op,code] of [['autoModel','ordinary_search_available'],['web_search','found_public_rss'],['web_fetch','read_public_https'],['autoModel','web_final_plain'],['autoReply','callback_and_echo']]) {
    assert.equal(logs.filter(r=>r.operation===op && r.code===code).length,1,code);
  }
  assert.ok(logs.some(r=>r.operation==='autoRun' && r.code.endsWith('_plain_web')));
  assert.doesNotMatch(JSON.stringify(logs),/最近AI界|小鲸鱼|https:|OFFLINE_ARTICLE_ONLY|SYNTHETIC/);
});

test('ordinary web opt-in is invalid without the ordinary grant or a saved web capability',async t=>{
  const x=await autoFixture(t); enableExtended(x,{});
  for(const options of [{...autoExtended.options,ordinaryWeb:true},{...autoExtended.options,ordinary:false,ordinaryWeb:true},
    {...ordinarySearchGrant.options,ordinaryWeb:'true'},ordinarySearchGrant.options]) {
    assert.equal((await x.start({options})).code,'V2_TOOLING_INVALID');
  }
  assert.equal(x.f.decrypts.length,0); assert.equal(x.ready().length,0);
});

test('ordinary web opt-in still allows silence after reading, without publishing a control marker or creating memory',async t=>{
  const x=await whaleWebAnswerFixture(t,'【旁听】');
  x.f.store.saveMemoryPolicy(A,{...DEFAULT_MEMORY_POLICY,enabled:true});
  await x.calibrate(ordinarySearchGrant); x.recv(x.record('有人知道最近 AI 的消息吗'));
  await untilAuto(()=>x.calls.length===4,'no search completion'); await waitTurn();
  const {workbench}=await x.status(); assert.equal(workbench.phase,'waiting');
  assert.equal(workbench.auto.ordinary.ignored,1);assert.equal(x.ready().length,0);
  assert.deepEqual(workbench.toolTrail.map(t=>t.tool),['web_search','web_fetch']);
  assert.deepEqual((await archiveView(x)).view.scopes,[]);
});

test('ordinary web with only direct links saved exposes no search and no unrelated tools',async t=>{
  const calls=[],pages=[];
  const x=await autoFixture(t,async(_,req)=>{
    calls.push(JSON.parse(req.body)); return calls.length===1 ? textReply('【旁听】') : calls.length===2 ? toolReply('web_read_link',{link_index:1}) : textReply('文章讲的是模型评估。');
  },async url=>{pages.push(url.href);return publicFixture('text/html','<title>评估</title><article>公开模型评估。This article is a synthetic public example that does not use any network.</article>');});
  enableExtended(x,{webReadLink:true,reportFeedback:true,waitMessages:true,ownDrafts:true,memoryQuery:true});
  await x.calibrate(ordinarySearchGrant); x.recv(x.record('我先去吃饭了')); await untilAuto(()=>calls.length===1,'missing decision'); await waitTurn();
  assert.equal(calls[0].tools,undefined);assert.equal(pages.length,0);
  x.recv(x.record('能看看 https://example.com/news 吗？')); const job=await nextClaim(x,1);
  assert.equal(job.text,'文章讲的是模型评估。');assert.deepEqual(pages,['https://example.com/news']);
  assert.deepEqual(calls[1].tools.map(t=>t.function.name),['web_read_link']);
  assert.match(calls[2].messages[0].content,/网页阅读已完成/);
});

const autoPictureOptions={options:{...ordinarySearchGrant.options,pictures:true}};
async function photoHost(t,responder) {
  const tmp=fs.realpathSync(os.tmpdir()); const work=fs.mkdtempSync(path.join(tmp,'longhun-next-photo-'));
  const root=path.join(work,'Tencent Files'), month=new Date(Date.now()+8*3600000).toISOString().slice(0,7);
  const storage=path.join(root,'123456789','nt_qq','nt_data','Pic',month);
  const digest='f'.repeat(32);
  const original=path.join(storage,'Ori',digest+'.jpg'), thumb=path.join(storage,'Thumb',digest+'_720.jpg');
  const photo=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAAXNSR0IArs4c6QAAAARnQU1BAACxjwv8YQUAAAAJcEhZcwAADsMAAA7DAcdvqGQAAAATSURBVBhXY2Bg+P+fAQ4aGP4DAB90A377lKv2AAAAAElFTkSuQmCC','base64');
  const redrawn=Buffer.from('ffd8ffc00011080002000203011100021100031100ffd9','hex');
  fs.mkdirSync(path.dirname(thumb),{recursive:true}); fs.writeFileSync(thumb,photo);
  t.after(()=>{if(path.dirname(work)===tmp && path.basename(work).startsWith('longhun-next-photo-') && fs.realpathSync(work)===work)fs.rmSync(work,{recursive:true,force:true,maxRetries:3});});
  const calls=[],decodes=[];
  const x=await autoFixture(t,async(_,req)=>{const body=JSON.parse(req.body);calls.push(body);return responder?responder(body,calls.length):textReply('箱子里有几包方便面。');},undefined,
    {qqMediaRoot:root,nativeImage:{createFromBuffer(bytes){decodes.push(Buffer.from(bytes));return {isEmpty:()=>false,getSize:()=>({width:2,height:2}),toBitmap:()=>Buffer.alloc(16)};},
      createFromBitmap:()=>({toJPEG:()=>redrawn})}});
  enableExtended(x,{getImages:true,webSearch:true,webFetch:true,getMessageDetail:true,waitMessages:true,memoryAppend:true});
  const pic=(overrides={})=>({elementType:2,picElement:{sourcePath:original,md5HexStr:digest,...overrides}});
  const picture=(items=[pic()],sender=B,patch={})=>x.record('',sender,{elements:items,...patch});
  return {...x,root,calls,decodes,pic,picture,original,thumb,photo,redrawn,digest};
}

test('auto picture: a solo photo then ordinary follow-up uses only its QQ thumbnail and sends no tool, path, prior memory or raw file',async t=>{
  const x=await photoHost(t);await x.calibrate(autoPictureOptions);
  const frame=x.picture();x.recv(frame);x.recv(frame);await waitTurn();
  assert.equal(x.calls.length,0);assert.equal(x.decodes.length,0);assert.equal((await x.status()).workbench.auto.pictures.received,1);
  const ask=x.record('你看看这张图片');x.recv(ask);x.recv(ask);
  await untilAuto(()=>x.ready().length>0 || x.calls.length>0,'no multimodal request');await waitTurn();
  const job=await nextClaim(x,1);assert.equal(job.text,'箱子里有几包方便面。');
  assert.equal(x.calls.length,1);assert.equal(x.calls[0].tools,undefined);assert.deepEqual(x.decodes,[x.photo]);
  assertProviderVisionBudget(x.calls[0]);
  assert.equal(x.calls[0].messages.length,2);const content=x.calls[0].messages.at(-1).content;
  assert.deepEqual(content,[{type:'text',text:'你看看这张图片'},{type:'image_url',image_url:{url:'data:image/jpeg;base64,'+x.redrawn.toString('base64')}}]);
  assert.doesNotMatch(JSON.stringify(x.calls),/Tencent Files|u_Fixture|ffffffffff|iVBORw0|9900009901|123456789/);
  x.ack(job.callbackId);x.echo(x.record(job.text,A,{msgId:job.msgId}));await waitTurn();
  assert.deepEqual((await archiveView(x)).view.scopes,[]);
  const status=await x.status();assert.equal(status.workbench.auto.pictures.answered,1);assert.equal(status.workbench.auto.ordinary.sent,1);
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  assert.ok(logs.some(l=>l.operation==='autoImage' && l.code==='thumbnail_ready'));
  assert.doesNotMatch(JSON.stringify([status,logs]),/Tencent Files|ffffffffff|iVBORw0|箱子里|data:image|你看看这张/);
});

test('auto picture: opted-in mixed mention and photo use the original even without ordinary mode and do not change text tools',async t=>{
  const x=await photoHost(t);fs.mkdirSync(path.dirname(x.original),{recursive:true});fs.writeFileSync(x.original,x.photo);
  await x.calibrate({options:{queue:true,memory:false,tools:false,pictures:true}});
  const msg=x.mention('这是什么');msg.elements.push(x.pic());x.recv(msg);
  const job=await nextClaim(x,1);assert.ok(x.calls[0].messages.at(-1).content[1].image_url);
  x.ack(job.callbackId);x.echo(x.record(job.text,A,{msgId:job.msgId}));await waitTurn();
  x.recv(x.mention('查下最新新闻'));await nextClaim(x,2);
  assert.equal(typeof x.calls[1].messages.at(-1).content,'string');assert.ok(x.calls[1].tools.some(t=>t.function.name==='web_search'));
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  assert.ok(logs.some(l=>l.operation==='autoImage' && l.code==='original_ready'));
});

test('auto picture never attaches across senders, groups, own messages, unrelated text, disabled grants or re-calibration',async t=>{
  const x=await photoHost(t,()=>textReply('【旁听】'));await x.calibrate(ordinarySearchGrant);
  x.recv(x.picture()); await waitTurn();assert.equal((await x.status()).workbench.auto.pictures,undefined);
  await x.host.invoke('stopReception',x.event,x.auth);await x.calibrate(autoPictureOptions);
  x.recv(x.picture([x.pic()],A));x.recv(x.picture([x.pic()],B,{peerUid:'123456789'}));x.recv(x.picture([x.pic()],B,{msgTime:1}));
  x.recv(x.picture([x.pic({isFlashPic:true})]));assert.equal((await x.status()).workbench.auto.pictures.received,0);
  x.recv(x.picture());x.recv(x.record('你看看这张图片','u_Different_Speaker'));x.recv(x.record('今天天气怎么样'));
  await untilAuto(()=>x.calls.length===2,'no isolated text turns');await waitTurn();
  await x.host.invoke('stopReception',x.event,x.auth);await x.calibrate(autoPictureOptions);
  x.recv(x.record('看看这张图')); await untilAuto(()=>x.calls.length===3,'rearmed text');await waitTurn();
  assert.ok(x.calls.every(c=>typeof c.messages.at(-1).content==='string'));assert.equal(x.decodes.length,0);
});

test('auto picture: bad path, ambiguous identity and provider rejection cannot send fake text or take the bot down',async t=>{
  const x=await photoHost(t,(_,n)=>n===1 ? new Response('fake invalid image',{status:400}) : textReply('在的'));
  await x.calibrate(autoPictureOptions);
  x.recv(x.picture([x.pic({md5HexStr:'a'.repeat(32)})]));x.recv(x.record('你看看这张图片')); await waitTurn();
  let b=(await x.status()).workbench;assert.equal(b.auto.pictures.last,'IMAGE_BINDING');assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);
  x.recv(x.picture());x.recv(x.record('看看这张图片'));await untilAuto(()=>x.calls.length===1,'no provider attempt');await waitTurn();
  b=(await x.status()).workbench;assert.equal(b.phase,'waiting');assert.equal(b.auto.pictures.last,'IMAGE_PROVIDER_REJECTED');assert.equal(x.ready().length,0);
  x.recv(x.mention('在吗'));assert.equal((await nextClaim(x,1)).text,'在的');assert.equal(x.calls.length,2);
});

test('picture preflight challenges the actual model with a random color grid, no QQ data, and one request only',async t=>{
  const calls=[];let answer='';
  const x=await autoFixture(t,async(_,req)=>{calls.push(JSON.parse(req.body));return textReply(calls.length===1?answer:'UNKNOWN');},undefined,
    {nativeImage:{createFromBitmap(pixels,{width,height}){
      assert.equal(width,480);assert.equal(height,320);answer='';
      for(let i=0;i<6;i++) {
        const n=((Math.floor(i/3)*160+80)*480+(i%3)*160+80)*4;
        answer+=({'0000ffff':'R','00ff00ff':'G','ff0000ff':'B','00ffffff':'Y'})[pixels.subarray(n,n+4).toString('hex')];
      }
      assert.equal(answer.length,6);return {toJPEG:()=>Buffer.from('ffd8ffc00011080002000203011100021100031100ffd9','hex')};
    }}});
  x.configure();x.f.store.saveV2(A,{...V2_DEFAULT,minIntervalSeconds:0});
  x.f.store.saveRoles(A,{active:WHALE_PERSONA_ID,maxInjectChars:6000,roles:[]});
  const probe=patch=>x.host.invoke('testAutoModel',x.event,{...x.auth,vision:true,...patch});
  assert.equal((await probe({confirm:false})).code,'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await probe({image:'not-an-input'})).code,'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await probe({vision:'true'})).code,'CONNECTION_CONFIRM_REQUIRED');assert.equal(calls.length,0);
  assert.deepEqual(await probe(),{ok:true,visionCheck:true,matched:true});
  assert.equal(calls[0].tools,undefined);assert.equal(calls[0].messages.length,2);
  assert.equal(calls[0].messages[1].content[1].type,'image_url');
  assertProviderVisionBudget(calls[0]);
  assert.ok(!calls[0].messages[1].content[0].text.includes(answer));
  assert.doesNotMatch(JSON.stringify(calls),/u_Fixture|9900009901|小鲸鱼|校准|SYNTHETIC/);
  assert.deepEqual(await probe(),{ok:true,visionCheck:true,matched:false});assert.equal(calls.length,2);
  assert.equal(x.ready().length,0);assert.equal((await x.status()).workbench.phase,'idle');
});

test('auto picture permission requires a live saved getImages flag, boolean grants, and opt-in to ordinary chat for standalone images',async t=>{
  const x=await photoHost(t);x.f.store.saveV2Tooling(A,DEFAULT_V2_TOOLING);
  assert.equal((await x.start(autoPictureOptions)).code,'PI_TOOL_NOT_ALLOWED');
  for (const options of [{...autoExtended.options,pictures:'yes'}, {...autoExtended.options,soloPictures:true},
    {...autoExtended.options,pictures:true,soloPictures:true,ordinary:false},{...autoPictureOptions.options,path:x.original}])
      assert.equal((await x.start({options})).code,'V2_TOOLING_INVALID');
  assert.equal(x.calls.length,0);assert.equal(x.decodes.length,0);
});

test('auto picture updates supply a missing exact same-message path; other-actor overwrites and other ID updates do not bind',async t=>{
  const x=await photoHost(t);await x.calibrate(autoPictureOptions);
  const m=x.picture([x.pic({sourcePath:''})]);x.recv(m);
  assert.equal((await x.status()).workbench.auto.pictures.last,'waiting_path');
  x.push('onActiveMsgInfoUpdate',{msgList:[x.picture([x.pic()],A,{msgId:m.msgId}),x.picture()]});
  x.recv(x.record('请看看图里有什么'));await waitTurn();
  x.push('onActiveMsgInfoUpdate',{msgList:[x.picture([x.pic({sourcePath:'',thumbPath:new Map([[720,x.thumb]])})],B,{msgId:m.msgId})]});
  const job=await nextClaim(x,1);assert.equal(job.text,'箱子里有几包方便面。');assert.equal(x.calls.length,1);
});

test('auto picture multi-image messages deliver all eligible pictures once and cannot silently send part of an oversized album',async t=>{
  const x=await photoHost(t);await x.calibrate(autoPictureOptions);
  const text={elementType:1,textElement:{content:'看图比较'}};
  x.recv(x.picture([text,x.pic(),x.pic(),x.pic(),x.pic()]));await waitTurn();
  assert.equal((await x.status()).workbench.auto.pictures.last,'IMAGE_SIZE'); assert.equal(x.calls.length,0);
  const otherId='e'.repeat(32);const otherPath=x.thumb.replace(x.digest,otherId);fs.writeFileSync(otherPath,x.photo);
  x.recv(x.picture([text,x.pic(),x.pic({md5HexStr:otherId,sourcePath:'',thumbPath:{720:otherPath}})]));
  await nextClaim(x,1); assert.equal(x.calls.length,1);
  assert.deepEqual(x.calls[0].messages[1].content.map(c=>c.type),['text','image_url','image_url']);
});

test('stop during missing cache and late completion never upload stale pictures',async t=>{
  const x=await photoHost(t);await x.calibrate(autoPictureOptions);
  x.recv(x.picture([x.pic({sourcePath:''})])); x.recv(x.record('你看看这张图'));await waitTurn();
  const s=await x.status();assert.equal(s.workbench.phase,'drafting');
  await x.host.invoke('stopReception',x.event,x.auth);await waitTurn();
  assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);assert.equal(x.decodes.length,0);
});

test('vision check distinguishes a length cutoff from a mismatched challenge and never retries, logs partial output, or posts a message',async t=>{
  const x=await photoHost(t,body=>{
    assertProviderVisionBudget(body);
    return Response.json({usage:{completion_tokens:2048},choices:[{finish_reason:'length',message:{role:'assistant',content:'PARTIAL_PROBE',reasoning_content:'NOT_FOR_LOGS'}}]});
  });
  const result=await x.host.invoke('testAutoModel',x.event,{...x.auth,vision:true});
  assert.deepEqual(result,{ok:false,code:'MODEL_VISION_TRUNCATED'});
  assert.equal(x.calls.length,1);assert.equal(x.ready().length,0);
  const rows=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  assert.ok(rows.some(r=>r.operation==='autoImage' && r.code==='probe_provider_default'));
  assert.ok(rows.some(r=>r.operation==='autoImage' && r.code==='MODEL_VISION_TRUNCATED'));
  assert.doesNotMatch(JSON.stringify([result,rows]),/PARTIAL_PROBE|NOT_FOR_LOGS|probe_mismatch|data:image/);
  assert.equal((await x.status()).testing,false);
});

test('a truncated group image is skipped, never replayed or archived; text after it still uses 384 tokens',async t=>{
  const x=await photoHost(t,(_,n)=>n===1 ? Response.json({choices:[{finish_reason:'length',message:{role:'assistant',content:'不能发出的半句话'}}]}) : textReply('可以继续。'));
  await x.calibrate(autoPictureOptions);
  const msg=x.mention('请看图'); msg.elements.push(x.pic());x.recv(msg);x.recv(msg);
  await untilAuto(()=>x.calls.length===1,'expected photo attempt'); await waitTurn();
  const b=(await x.status()).workbench;
  assert.equal(b.phase,'waiting');assert.equal(b.auto.pictures.last,'MODEL_VISION_TRUNCATED');assert.equal(b.auto.skipped,1);
  assert.equal(x.ready().length,0);assert.deepEqual((await archiveView(x)).view.scopes,[]);
  x.recv(x.mention('继续聊天'));const job=await nextClaim(x,1);assert.equal(job.text,'可以继续。');
  assertProviderVisionBudget(x.calls[0]);
  assert.equal(x.calls[1].max_tokens,384);
});

test('automatic vision accepts reported output usage above the previous 2048 ceiling without relaxing the visible reply check',async t=>{
  const x=await photoHost(t,body=>{
    assertProviderVisionBudget(body);
    return Response.json({usage:{prompt_tokens:300,completion_tokens:3700,total_tokens:4000},choices:[{finish_reason:'stop',message:{role:'assistant',content:'图中有一箱食物。'}}]});
  });
  await x.calibrate(autoPictureOptions);
  const msg=x.mention('看一下图片');msg.elements.push(x.pic());x.recv(msg);
  const job=await nextClaim(x,1);assert.equal(job.text,'图中有一箱食物。');assert.equal(x.calls.length,1);
  assert.equal((await x.status()).workbench.metrics.total,4000);
});

// Test each QQ step via synthetic Electron events and the real, sandboxed preload source.
const voiceTestOpts={options:{queue:false,memory:false,tools:false,voice:true,voiceTest:true}};
const voiceLiveOpts={options:{...ordinarySearchGrant.options,voice:true}};
const wallTimeout=globalThis.setTimeout;
async function voiceRunFixture(t,testOnly=true,advance=null) {
  const calls=[];
  const x=await autoFixture(t,async(_,req)=>{calls.push(JSON.parse(req.body));return textReply('今天也很开心。');},undefined,{qqVersion:'9.9.38-55173'});
  const root=path.join(x.f.root,'Tencent Files'),pttDir=path.join(root,'1234567890','nt_qq','nt_data','Ptt','2026-12','Ori');
  fs.mkdirSync(pttDir,{recursive:true});
  enableExtended(x,{getVoiceText:true,memoryQuery:true,waitMessages:true,webSearch:true,webFetch:true,reportFeedback:true});
  await x.calibrate(testOnly?voiceTestOpts:voiceLiveOpts);
  const {wc}=x;let n=0;
  const notices=()=>x.frames.filter(row=>row[1]==='longhun-next:voice-ready');
  const claim=()=>wc.ipc.handlers.get('longhun-next:claimVoiceText');
  const peer={chatType:2,peerUid:TEST_GROUP,guildId:'0'};
  function record(sender=B,override={}) {
    const i=++n;
    const el={elementType:4,elementId:String(900+i),elementGroupId:0,extBufForUI:new Uint8Array(0),textElement:null,faceElement:null,
      picElement:null,replyElement:null,pttElement:{fileName:'test.amr',filePath:'',duration:4,voiceType:0,playState:0,
        canConvert2Text:false,md5HexStr:String(i).padStart(32,'0'),fileUuid:'PRIVATE_FILE_REF_'+i,fileSize:'1500',text:'',waveAmplitudes:[]}};
    const ptt=el.pttElement;ptt.fileName=ptt.md5HexStr+'.amr';ptt.filePath=path.join(pttDir,ptt.fileName);
    fs.writeFileSync(ptt.filePath,Buffer.alloc(Number(ptt.fileSize)));
    return x.record('',sender,{elements:[el],...override});
  }
  function manual(m,callbackId='manual-callback',target=wc){
    target.ipc.emit('RM_IPCFROM_RENDERER'+target.id,x.route(target),{type:'request',callbackId,eventName:'ntApi',peerId:target.id},
      {cmdName:'nodeIKernelMsgService/translatePtt2Text',cmdType:'invoke',payload:[{msgId:m.msgId,peer,msgElement:m.elements[0]},undefined]});
  }
  function update(m,text,target=wc){const copy=structuredClone(m);copy.elements[0].pttElement.text=text;x.push('onActiveMsgInfoUpdate',{msgList:[copy]},target);}
  const approve=(proof,from=x.event)=>x.host.invoke('changeV2Runtime',from,{...x.auth,action:'confirm_voice',proof});
  async function manualPass(){
    const m=record();x.recv(m);x.recv(m);manual(m);manual(m);update(m,'苹果，香蕉。');
    assert.equal((await x.status()).workbench.voiceProof,undefined);
    x.ack('manual-callback');const {workbench}=await x.status();assert.equal(workbench.auto.voice.phase,'confirm_sample');
    assert.equal((await approve('forged')).ok,false);assert.equal((await approve(workbench.voiceProof,view())).ok,false);
    assert.equal((await approve(workbench.voiceProof)).ok,true);assert.equal((await approve(workbench.voiceProof)).ok,false);
    return m;
  }
  const {runInNewContext}=await import('node:vm'); const ipcRenderer=new EventEmitter(),outbound=[];
  ipcRenderer.invoke=async (key,body)=>structuredClone(await wc.ipc.handlers.get(key)(x.route(wc),structuredClone(body)));
  ipcRenderer.send=(channel,...args)=>{
    const projected=structuredClone(args);outbound.push([channel,...projected]);wc.ipc.emit(channel,x.route(wc),...projected);
  };
  runInNewContext(fs.readFileSync(new URL('../src/preload.js',import.meta.url),'utf8'),{
    Date,process:{isMainFrame:true},require:name=>{assert.equal(name,'electron');return {ipcRenderer,contextBridge:{exposeInMainWorld(){}}};}
  });
  async function awaitGrant(index=1) {
    for(let i=0;i<300 && notices().length<index && claim();i++) {
      await new Promise(resolve=>wallTimeout(resolve,advance?3:10));
      if(advance)advance(210);
    }
    assert.equal(notices().length,index,JSON.stringify((await x.status()).workbench?.auto?.voice));
  }
  async function submit(m,expected=m.elements[0]){
    const prior=outbound.length;x.recv(m);x.recv(m);await awaitGrant(prior+1);
    const nonce=notices().at(-1)?.[2];assert.ok(nonce,JSON.stringify((await x.status()).workbench?.auto?.voice));
    const [handle]=ipcRenderer.listeners('longhun-next:voice-ready');
    await handle({senderId:1},nonce);await handle({senderId:0},nonce);await handle({senderId:0},nonce);
    assert.equal(outbound.length,prior+1);assert.equal(claim()(x.route(wc),{nonce}),null);
    const [channel,meta,frame]=outbound.at(-1);assert.equal(channel,'RM_IPCFROM_RENDERER'+wc.id);
    assert.equal(frame.cmdName,'nodeIKernelMsgService/translatePtt2Text');
    assert.deepEqual(frame.payload,[{msgId:m.msgId,peer,msgElement:expected},undefined]);return meta.callbackId;
  }
  async function trialPass(){
    await manualPass(); const m=record(); const cb=await submit(m);x.ack(cb); update(m,'蓝天白云！');await waitTurn();return m;
  }
  return {...x,recordVoice:record,update,notices,root,awaitGrant,claimVoice:claim,manual,approve,manualPass,submit,trialPass,outbound,calls};
}

test('native voice self-test: one calibrated conversion, callback 0, matched transcript, no model or chat dispatch',async t=>{
  const x=await voiceRunFixture(t);assert.equal(x.wc.ipc.handlers.has(x.claimName),false);
  x.recv(x.mention('这不是语音'));x.recv(x.record('普通文字'));x.recv(x.recordVoice(A));x.recv(x.recordVoice(B,{peerUid:'987654321'}));
  x.recv(x.recordVoice(B,{msgTime:1}));x.recv(x.recordVoice(),x.other);
  assert.equal((await x.status()).workbench.auto.voice.received,0);
  await x.trialPass();const s=await x.status();assert.equal(s.workbench.phase,'idle');assert.equal(s.autoSummary.lastCode,'voice_passed');
  assert.equal(s.autoSummary.voice.verified,true);assert.equal(s.autoSummary.voice.submitted,1);assert.equal(s.autoSummary.voice.converted,1);
  assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);assert.equal(x.claimVoice(),undefined);
  assert.equal(x.wc.send,x.original);assert.equal(x.wc.ipc.listenerCount('RM_IPCFROM_RENDERER'+x.wc.id),0);
  const log=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  for(const code of ['manual_wire','manual_callback_zero','confirm_sample','wait_trial','wait_cache','cache_ready','claimed','auto_wire','auto_callback_zero','passed'])
    assert.equal(log.filter(r=>r.operation==='autoVoice' && r.code===code).length,1,code);
  assert.doesNotMatch(JSON.stringify([log,s.autoSummary]),/苹果|蓝天|PRIVATE_FILE_REF|u_Fixture|\.amr|manual-callback/);
});

test('native voice reply: only a confirmed new transcript enters Pi once, not the audio, history, tools or test phrases',async t=>{
  const x=await voiceRunFixture(t,false);await x.trialPass();
  assert.equal((await x.status()).workbench.auto.voice.phase,'active');assert.equal(x.calls.length,0);
  const m=x.recordVoice('u_NewSpeaker');const cb=await x.submit(m);
  x.update({...m,msgId:'999999'},'错误消息');x.update({...m,senderUid:B},'其他发言者');x.update({...m,peerUid:'8888888'},'其他群');
  x.update(m,'错误窗口',x.other);x.update(m,'你今天心情怎么样？');await waitTurn();assert.equal(x.calls.length,0);
  x.ack(cb);x.ack(cb);x.update(m,'你今天心情怎么样？');const answer=await nextClaim(x,1);
  assert.equal(answer.text,'今天也很开心。');assert.equal(x.calls.length,1);assert.equal(x.calls[0].tools,undefined);
  assert.match(x.calls[0].messages.at(-1).content,/你今天心情怎么样/);assert.equal(x.calls[0].max_tokens,384);
  assert.doesNotMatch(JSON.stringify(x.calls),/苹果香蕉|蓝天白云|PRIVATE_FILE_REF|错误消息|其他发言者|其他群|错误窗口|u_NewSpeaker|\.amr/);
  x.ack(answer.callbackId);x.echo(x.record(answer.text,A,{msgId:answer.msgId}));await waitTurn();
  assert.deepEqual((await archiveView(x)).view.scopes,[]);assert.equal((await x.status()).workbench.auto.sent,1);
  const sensitive=x.recordVoice();const key=await x.submit(sensitive);x.ack(key);x.update(sensitive,'密码=这是一个虚拟测试');await waitTurn();
  assert.equal(x.calls.length,1);
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  assert.ok(logs.some(r=>r.code==='reply_confirmed'));assert.doesNotMatch(JSON.stringify(logs),/心情|虚拟测试|PRIVATE_FILE_REF/);
});

test('native voice test fails closed on another sender, changed element, nonzero callback or manual interference',async t=>{
  for(const reason of ['template_changed','callback_failed','interference','wrong_trial','reused_sample']) {
    const x=await voiceRunFixture(t);const first=await x.manualPass();
    x.recv(x.recordVoice('u_OtherActor'));await waitTurn();assert.equal(x.notices().length,0);
    const m=x.recordVoice();
    if(reason==='template_changed'){m.elements[0].pttElement.extraFlag=1;x.recv(m);}
    else if(reason==='reused_sample'){m.elements=first.elements;x.recv(m);}
    else {const cb=await x.submit(m);if(reason==='callback_failed') x.ack(cb,2);else if(reason==='interference') x.manual(m,'interference');else {x.ack(cb);x.update(m,'其他内容');}}
    const s=await x.status();assert.equal(s.autoSummary?.voice.reason,reason);assert.equal(s.autoSummary.voice.verified,false);
    assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);assert.ok(x.outbound.length<=1);
  }
});

test('native voice claim rejected across a window or epoch and after cancellation; no repeated submit',async t=>{
  for(const reason of ['stop','login','close']) {
    const x=await voiceRunFixture(t);await x.manualPass();x.recv(x.recordVoice());await x.awaitGrant();
    const nonce=x.notices()[0][2],claim=x.claimVoice();
    assert.equal(claim(x.route(x.other),{nonce}),null);assert.equal(claim(x.route(x.wc),{nonce,command:'other'}),null);
    if(reason==='stop') await x.host.invoke('stopReception',x.event,x.auth);
    if(reason==='login') x.host.login(B); if(reason==='close') x.wc.emit('destroyed');
    assert.equal(claim(x.route(x.wc),{nonce}),null);assert.equal(x.wc.ipc.handlers.size,0);assert.equal(x.calls.length,0);
  }
});

test('native voice-only diagnostic needs neither a chat credential nor the ordinary grant; it cannot escalate to an automatic reply',async t=>{
  const x=await autoFixture(t,()=>assert.fail('unexpected model call'));
  assert.equal((await x.start(voiceTestOpts)).code,'PI_TOOL_NOT_ALLOWED');
  x.f.store.saveV2Tooling(A,{...DEFAULT_V2_TOOLING,tools:{...DEFAULT_V2_TOOLING.tools,getVoiceText:true}});
  for(const patch of [{voice:false},{queue:true},{ordinary:true},{pictures:true},{memory:true},{tools:true},{voice:'true'},{voiceTest:false}]) {
    assert.equal((await x.start({options:{...voiceTestOpts.options,...patch}})).code,'V2_TOOLING_INVALID');
  }
  await x.calibrate(voiceTestOpts);assert.equal(x.f.decrypts.length,0);assert.equal(x.wc.ipc.handlers.has(x.claimName),false);
  assert.equal((await x.status()).workbench.auto.voice.phase,'wait_sample');
  await x.host.invoke('stopReception',x.event,x.auth);assert.equal(x.wc.ipc.handlers.size,0);
});

test('native voice-only verification accepts a complete ordered proof but not old or incomplete evidence',async t=>{
  const {readRun,evaluateRun}=await import('../scripts/verify-auto-run.mjs');
  const x=await voiceRunFixture(t);await x.trialPass();
  const folder=x.f.store.auditLocation(A);const files=fs.readdirSync(folder).filter(n=>n.endsWith('.jsonl')).map(n=>path.join(folder,n));
  const summary=readRun(files);assert.equal(summary.nativeVoiceVerified,true,JSON.stringify(summary));assert.equal(summary.localChainVerified,false);
  const rows=files.flatMap(f=>fs.readFileSync(f,'utf8').trim().split('\n').map(s=>JSON.parse(s)));
  for(const code of ['manual_wire','manual_callback_zero','wait_trial','wait_cache','cache_ready','claimed','auto_wire','auto_callback_zero','passed','voice_passed'])
    assert.equal(evaluateRun(rows.filter(v=>v.code!==code)).nativeVoiceVerified,false,code);
  const copy=rows.slice(); const claimed=copy.findIndex(r=>r.code==='claimed'); copy.splice(claimed,0,copy[claimed]);
  assert.equal(evaluateRun(copy).nativeVoiceVerified,false);
});

test('native voice timeouts fail without resubmitting, and tested controls do not survive an access revocation',async t=>{
  t.mock.timers.enable({apis:['setTimeout','Date'],now:Date.now()});
  for(const kind of ['manual_timeout','unclaimed','no_text','no_callback','revoke']) {
    const x=await voiceRunFixture(t,true,ms=>t.mock.timers.tick(ms));
    if(kind==='manual_timeout'){x.recv(x.recordVoice());t.mock.timers.tick(45001);}
    else {
      await x.manualPass();const m=x.recordVoice();
      if(kind==='unclaimed' || kind==='revoke') {
        x.recv(m);await x.awaitGrant();
        if(kind==='revoke') {
          const nonce=x.notices()[0][2];x.f.store.saveAccess(A,{allowGroups:[TEST_GROUP],denyGroups:[TEST_GROUP]});
          assert.equal(x.claimVoice()(x.route(x.wc),{nonce}),null);assert.equal(x.wc.ipc.handlers.size,0);continue;
        }
        t.mock.timers.tick(3001);
      } else {
        const callback=await x.submit(m);
        if(kind==='no_text') x.ack(callback);else x.update(m,'蓝天白云');
        t.mock.timers.tick(45001);
      }
    }
    const status=await x.status();assert.equal(status.autoSummary.voice.reason,kind);assert.equal(status.autoSummary.voice.verified,false);
    t.mock.timers.tick(300001);assert.ok(x.outbound.length<=1);assert.equal(x.ready().length,0);
  }
});

test('native voice trial rejects stale or unrelated updates and untrusted file targets before any automatic dispatch',async t=>{
  const x=await voiceRunFixture(t); const m=x.recordVoice(); x.recv(m);x.manual(m);x.ack('manual-callback');
  const changed=structuredClone(m);changed.elements[0].elementId='987654'; x.update(changed,'苹果香蕉');
  assert.equal((await x.status()).workbench.voiceProof,undefined);
  x.update(m,'苹果香蕉');const b=(await x.status()).workbench;
  assert.equal((await x.approve(b.voiceProof)).ok,true);
  const bad=x.recordVoice();bad.elements[0].pttElement.filePath='C:/outside/not-a-qq-audio-file.amr';x.recv(bad);await waitTurn();
  const s=await x.status();assert.equal(s.autoSummary.voice.reason,'ptt_path');assert.equal(x.notices().length,0);
  assert.equal(x.calls.length,0);assert.equal(x.outbound.length,0);
});

test('native voice accepts QQ view metadata without forwarding UI buffers, extension objects, or unrelated local properties',async t=>{
  const x=await voiceRunFixture(t),root=x.root;
  const input=(n,fileSize)=>{
    const m=x.recordVoice(),e=m.elements[0],p=e.pttElement;
    e.elementId=String(1234567890123456700n+BigInt(n));e.extBufForUI=new Map();e.renderStatus=0;
    e.sparePlaceholder=undefined;e.someOtherElement=null;
    Object.assign(p,{fileName:p.md5HexStr+'.amr',fileSize:String(fileSize),duration:'4',formatType:1,
      filePath:path.join(root,'1234567890','nt_qq','nt_data','Ptt','2026-12','Ori',p.md5HexStr+'.amr'),
      isInApplicationDataPath:true,debugInfo:{name:'NOT_FOR_LOGS'},downloadUrl:'https://invalid.example/no-fetch'});
    fs.writeFileSync(p.filePath,Buffer.alloc(fileSize));
    return m;
  };
  const sample=input(1,6125); x.recv(sample); assert.equal((await x.status()).workbench.auto.voice.phase,'manual');
  const manual=structuredClone(sample);delete manual.elements[0].renderStatus;manual.elements[0].extBufForUI=new Uint8Array(0);
  manual.elements[0].pttElement.playState=1;manual.elements[0].pttElement.duration=4;
  x.manual(manual);x.ack('manual-callback');x.update(manual,'苹果，香蕉。');
  assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
  const m=input(2,4909),expected=structuredClone(m.elements[0]);
  delete expected.extBufForUI;delete expected.renderStatus;delete expected.sparePlaceholder;
  assert.equal(expected.pttElement.isInApplicationDataPath,true);delete expected.pttElement.debugInfo;delete expected.pttElement.downloadUrl;
  expected.pttElement.duration=4;
  const cb=await x.submit(m,expected);x.update(m,'蓝天白云');x.ack(cb);await waitTurn();
  const summary=(await x.status()).autoSummary;
  assert.equal(summary.voice.verified,true);assert.equal(summary.voice.received,2);assert.equal(summary.voice.submitted,1);
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  assert.doesNotMatch(JSON.stringify([summary,logs]),/NOT_FOR_LOGS|\.amr|PRIVATE_FILE_REF|invalid.example|合成语音|苹果|蓝天/);
  assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);
});

test('native voice completes missing first-sample metadata via the bound operator request and waits for the exact second PTT before issuing one grant',async t=>{
  const x=await voiceRunFixture(t);const m=x.recordVoice(),partial=structuredClone(m);
  partial.elements[0].pttElement.fileSize='0';partial.elements[0].pttElement.duration=0;
  x.recv(partial);assert.equal((await x.status()).workbench.auto.voice.phase,'manual');
  x.manual(m);x.ack('manual-callback');x.update(m,'苹果香蕉');
  assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
  const b=x.recordVoice(),early=structuredClone(b);early.elements[0].pttElement.fileUuid='';x.recv(early);
  assert.equal((await x.status()).workbench.auto.voice.phase,'wait_metadata');assert.equal(x.notices().length,0);
  assert.equal(x.claimVoice()(x.route(x.wc),{nonce:undefined}),null);
  x.push('onActiveMsgInfoUpdate',{msgList:[{...b,msgId:'555'},{...b,senderUid:A},{...b,peerUid:'987654321'}]});await waitTurn();
  assert.equal(x.notices().length,0);
  x.push('onActiveMsgInfoUpdate',{msgList:[b]});await x.awaitGrant();assert.equal(x.notices().length,1);
  const cb=await x.submit(b);x.ack(cb);x.update(b,'蓝天，白云。');await waitTurn();
  assert.equal((await x.status()).autoSummary.voice.verified,true);assert.equal(x.outbound.length,1);
  assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);
});

test('native voice first sample is counted even when a required field fails, with precise redacted diagnostics',async t=>{
  for(const [code,edit] of [
    ['ptt_duration',e=>e.pttElement.duration=61],['ptt_size',e=>e.pttElement.fileSize='99999999'],
    ['ptt_uuid',e=>e.pttElement.fileUuid='PRIVATE FILE ID'],['ptt_digest',e=>e.pttElement.md5HexStr='PRIVATE_DIGEST'],
    ['ptt_element_id',e=>e.elementId='PRIVATE_ID'],['ptt_filename',e=>e.pttElement.fileName='../PRIVATE_FILE.amr'],
    ['ptt_mixed',e=>e.picElement={sourcePath:'PRIVATE_PATH'}],
    ['ptt_accessor',e=>Object.defineProperty(e.pttElement,'duration',{get(){throw Error('getter called');}})]
  ]) {
    const x=await voiceRunFixture(t);const m=x.recordVoice();edit(m.elements[0]);x.recv(m);await waitTurn();
    const s=(await x.status()).autoSummary;assert.equal(s.voice.received,1,code);assert.equal(s.voice.reason,code);
    assert.equal(s.voice.submitted,0);assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);
    const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
    assert.ok(logs.some(r=>r.operation==='autoVoice'&&r.code===code));assert.doesNotMatch(JSON.stringify([s,logs]),/PRIVATE|getter called|\.amr/);
  }
});

test('native voice incomplete metadata times out or rejects swapped identities without an automatic submission',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  for (const swap of [false,true]) {
    const x=await voiceRunFixture(t);await x.manualPass();const m=x.recordVoice();
    const early=structuredClone(m);early.elements[0].pttElement.fileSize='0';x.recv(early);
    if(swap){m.elements[0].pttElement.fileUuid='different';x.recv(m);}else t.mock.timers.tick(4001);
    await waitTurn();const s=(await x.status()).autoSummary;assert.equal(s.voice.reason,swap?'wrong_target':'ptt_size');
    assert.equal(s.voice.submitted,0);assert.equal(x.notices().length,0);
  }
});

test('native voice waits through a missing and partially written QQ cache, refreshes only the bound transfer state and submits once',async t=>{
  const x=await voiceRunFixture(t);await x.manualPass();
  const m=x.recordVoice(), p=m.elements[0].pttElement;
  p.fileName='pending.amr';p.filePath=path.join(path.dirname(p.filePath),p.fileName);p.transferStatus=0;p.progress=0;
  x.recv(m); x.recv(m);
  const delay=ms=>new Promise(resolve=>wallTimeout(resolve,ms));
  await delay(80);assert.equal((await x.status()).workbench.auto.voice.phase,'wait_cache');assert.equal(x.notices().length,0);
  fs.writeFileSync(p.filePath,Buffer.alloc(500)); await delay(300);
  assert.equal(x.notices().length,0,'a short file is not ready');
  const ready=structuredClone(m);ready.elements[0].pttElement.transferStatus=2;ready.elements[0].pttElement.progress=100;
  x.push('onActiveMsgInfoUpdate',{msgList:[{...ready,senderUid:A},ready]});
  fs.appendFileSync(p.filePath,Buffer.alloc(1000));
  await delay(100);assert.equal(x.notices().length,0,'one size sample cannot grant a dispatch');
  await x.awaitGrant();const cb=await x.submit(m,ready.elements[0]);x.ack(cb);x.update(m,'蓝天白云');await waitTurn();
  const state=await x.status(); assert.equal(state.autoSummary.voice.verified,true);assert.equal(x.outbound.length,1);
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  for(const code of ['wait_cache','waiting_cache_missing','waiting_cache_size','cache_ready','claimed','auto_wire']) {
    assert.equal(logs.filter(row=>row.operation==='autoVoice'&&row.code===code).length,1,code);
  }
  assert.doesNotMatch(JSON.stringify([state.autoSummary,logs]),/pending\.amr|PRIVATE_FILE_REF|nt_data|蓝天白云/);
  assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);
});

test('native voice cancels cache waits on stop, media substitution and hardlinked files without offering a grant',async t=>{
  for(const action of ['stop','replace','link']){
    const x=await voiceRunFixture(t);await x.manualPass();const m=x.recordVoice(),file=m.elements[0].pttElement.filePath;
    if(action==='link')fs.linkSync(file,file+'.second');
    x.recv(m);
    if(action==='stop')await x.host.invoke('stopReception',x.event,x.auth);
    if(action==='replace') {
      const other=structuredClone(m);other.elements[0].pttElement.filePath=path.join(path.dirname(file),'different.amr');
      x.push('onActiveMsgInfoUpdate',{msgList:[other]});
    }
    await new Promise(resolve=>wallTimeout(resolve,action==='stop'?500:40));
    const s=await x.status();assert.equal(s.workbench.phase,'idle');
    if(action!=='stop')assert.equal(s.autoSummary.voice.reason,action==='link'?'cache_unsafe':'wrong_target');
    assert.equal(s.autoSummary.voice.submitted,0);assert.equal(x.notices().length,0);assert.equal(x.outbound.length,0);
  }
});

test('native voice rechecks the exact cached file at claim time and rejects changes after the ready notice',async t=>{
  const x=await voiceRunFixture(t);await x.manualPass();const m=x.recordVoice();x.recv(m);await x.awaitGrant();
  fs.truncateSync(m.elements[0].pttElement.filePath,10);
  const claim=x.claimVoice(),data={nonce:x.notices()[0][2]};
  const first=claim(x.route(x.wc),data);assert.equal(claim(x.route(x.wc),data),null);
  assert.equal(await first,null);assert.equal((await x.status()).autoSummary.voice.reason,'cache_changed');
  assert.equal(x.outbound.length,0);assert.equal(x.calls.length,0);
});

test('native voice missing or short cache expires without conversion or retry',async t=>{
  t.mock.timers.enable({apis:['setTimeout','Date'],now:Date.now()});
  for(const reason of ['cache_missing','cache_size','cache_no_path']){
    const x=await voiceRunFixture(t);await x.manualPass();const m=x.recordVoice(),p=m.elements[0].pttElement;
    if(reason==='cache_missing')p.filePath=path.join(path.dirname(p.filePath),'not-created.amr');
    if(reason==='cache_size')fs.truncateSync(p.filePath,1499);
    if(reason==='cache_no_path')p.filePath='';
    x.recv(m);await new Promise(resolve=>wallTimeout(resolve,35));
    t.mock.timers.tick(8001);await waitTurn();const s=await x.status();
    assert.equal(s.autoSummary.voice.reason,reason);assert.equal(s.autoSummary.voice.submitted,0);
    assert.equal(x.notices().length,0);assert.equal(x.calls.length,0);
  }
});

test('native voice failure diagnostics distinguish an explicit nonzero result from an unrecognized callback without raw response leakage',async t=>{
  for(const code of [-7,{message:'PRIVATE_CALLBACK_PAYLOAD'}]){
    const x=await voiceRunFixture(t);await x.manualPass();const cb=await x.submit(x.recordVoice());x.ack(cb,code);await waitTurn();
    const s=(await x.status()).autoSummary.voice;const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
    assert.equal(s.reason,code===-7?'callback_failed':'callback_unrecognized');assert.equal(s.callbackCode,code===-7?-7:undefined);
    if(code===-7)assert.ok(logs.some(row=>row.operation==='autoVoice'&&row.code==='auto_result_minus_7'));
    else assert.ok(logs.some(row=>row.operation==='autoVoice'&&row.code==='auto_callback_shape_result'));
    assert.doesNotMatch(JSON.stringify([s,logs]),/PRIVATE_CALLBACK_PAYLOAD|PRIVATE_FILE_REF|\.amr/);
    assert.equal(s.submitted,1);assert.equal(s.verified,false);assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);
  }
});

// A non-result envelope is not an acknowledgement. Neither it nor a transcript
// alone is allowed to turn a one-shot submission into a successful self-test.
function voiceResponse(x,callbackId,payload) {
  x.wc.send('RM_IPCFROM_MAIN'+x.wc.id,{callbackId},payload);
}
test('native voice object notification may precede a genuine zero and the matching transcript without a second send',async t=>{
  const x=await voiceRunFixture(t);await x.manualPass();const m=x.recordVoice();const id=await x.submit(m);
  voiceResponse(x,id,{});voiceResponse(x,id,{data:{result:0}});
  let s=(await x.status()).workbench.auto.voice;
  assert.equal(s.phase,'wait_callback');assert.equal(s.verified,false);
  x.update(m,'蓝天白云');x.ack('not-the-bound-id');await waitTurn();
  assert.equal((await x.status()).workbench.auto.voice.verified,false);
  x.ack(id);await waitTurn();s=(await x.status()).autoSummary.voice;
  assert.equal(s.verified,true);assert.equal(s.submitted,1);assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);
  const {readRun}=await import('../scripts/verify-auto-run.mjs');const dir=x.f.store.auditLocation(A);
  assert.equal(readRun(fs.readdirSync(dir).filter(n=>n.endsWith('.jsonl')).map(n=>path.join(dir,n))).nativeVoiceVerified,true);
});

test('native voice a callback-tagged PTT update supplies at most text; it cannot replace the result',async t=>{
  const x=await voiceRunFixture(t);await x.manualPass();const m=x.recordVoice();const id=await x.submit(m);
  const updated=structuredClone(m);updated.elements[0].pttElement.text='蓝天白云。';
  const frame={cmdName:'nodeIKernelMsgListener/onActiveMsgInfoUpdate',payload:{msgList:[updated]}};
  voiceResponse(x,id,frame);await waitTurn();assert.equal((await x.status()).workbench.auto.voice.verified,false);
  x.ack(id);await waitTurn();assert.equal((await x.status()).autoSummary.voice.verified,true);
  assert.equal(x.outbound.length,1);assert.equal(x.ready().length,0);
});

test('native voice an unrecognized object does not extend the original 45s deadline or accept a text-only success',async t=>{
  t.mock.timers.enable({apis:['setTimeout','Date'],now:Date.now()});
  for(const text of [true,false]) {
    const x=await voiceRunFixture(t,true,n=>t.mock.timers.tick(n));await x.manualPass();const m=x.recordVoice(),id=await x.submit(m);
    t.mock.timers.tick(41000);voiceResponse(x,id,{errCode:0,unknown_key:'PRIVATE'});
    if(text)x.update(m,'蓝天白云');
    t.mock.timers.tick(4100);await waitTurn();x.ack(id);
    const v=(await x.status()).autoSummary.voice;
    assert.equal(v.reason,text?'text_without_ack':'callback_unrecognized');assert.equal(v.verified,false);
    assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);
  }
});

test('native voice rejects error envelopes and conflicting statuses, never serializing error text or unknown keys',async t=>{
  for(const packet of [{errCode:-3,errMsg:'PRIVATE_ERROR',raw_private_key:'SENSITIVE'},{error:{code:12,message:'PRIVATE_ERROR'}},{result:0,success:false}]) {
    const x=await voiceRunFixture(t);await x.manualPass();const m=x.recordVoice(),id=await x.submit(m);
    voiceResponse(x,id,packet);x.ack(id);x.update(m,'蓝天白云');await waitTurn();
    const summary=(await x.status()).autoSummary;const v=summary.voice;
    assert.equal(v.reason,'callback_error');assert.equal(v.verified,false);assert.equal(x.outbound.length,1);
    const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
    assert.doesNotMatch(JSON.stringify([summary,logs]),/raw_private_key|PRIVATE_ERROR|SENSITIVE|蓝天白云/);
    if(packet.errCode) {assert.equal(v.callbackCode,-3);assert.ok(logs.some(r=>r.code==='auto_cb_errCode_number'));}
  }
});

test('native voice uses only the confirmed empty placeholder shape and file-size type; never replays previous media or UI contents',async t=>{
  for(const kind of ['map','object','nonempty']) {
    const x=await voiceRunFixture(t);const a=x.recordVoice();
    a.elements[0].extBufForUI=kind==='object'?{}:new Map();
    x.recv(a);x.manual(a);x.ack('manual-callback');x.update(a,'苹果香蕉');
    assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
    const b=x.recordVoice(),bElem=b.elements[0];
    bElem.extBufForUI=kind==='object'?{}:new Map();
    if(kind==='nonempty')bElem.extBufForUI.set('NEVER_FORWARD','SECRET');
    bElem.pttElement.fileSize=1500;bElem.pttElement.playState=1;
    const expected=structuredClone(bElem);expected.pttElement.fileSize='1500';if(kind==='nonempty')delete expected.extBufForUI;
    const id=await x.submit(b,expected);x.ack(id);x.update(b,'蓝天白云');await waitTurn();
    assert.equal((await x.status()).autoSummary.voice.verified,true);
    assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);
  }
});


test('native voice forwards only calibrated safe PTT shapes, with the latest values of the bound second recording',async t=>{
  const x=await voiceRunFixture(t),a=x.recordVoice();
  const extend=m=>Object.assign(m.elements[0].pttElement,{
    isInApplicationDataPath:false,otherBusinessInfo:{aiVoiceType:0},storeID:0,fileBizId:'0',import_rich_media_context:new Uint8Array(0)
  });
  extend(a);
  x.recv(a);x.manual(a);x.ack('manual-callback');x.update(a,'苹果香蕉');
  assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
  const b=x.recordVoice();extend(b);x.recv(b);
  const ready=structuredClone(b);Object.assign(ready.elements[0].pttElement,{isInApplicationDataPath:true,otherBusinessInfo:{aiVoiceType:3}});
  x.push('onActiveMsgInfoUpdate',{msgList:[ready]});await x.awaitGrant();
  const cb=await x.submit(b,ready.elements[0]);x.ack(cb);x.update(b,'蓝天白云');await waitTurn();
  const summary=(await x.status()).autoSummary;assert.equal(summary.voice.verified,true);
  assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  for(const code of ['manual_ext_isInApplicationDataPath_bool','manual_ext_otherBusinessInfo_enum','manual_ext_import_rich_media_context_view','trial_ptt_applied_5'])
    assert.equal(logs.filter(row=>row.code===code).length,1,code);
  const {readRun}=await import('../scripts/verify-auto-run.mjs');const dir=x.f.store.auditLocation(A);
  assert.equal(readRun(fs.readdirSync(dir).filter(n=>n.endsWith('.jsonl')).map(n=>path.join(dir,n))).nativeVoiceVerified,true);
});

test('native voice excludes uncalibrated, opaque and accessor-backed extensions even from a valid manual sample',async t=>{
  const x=await voiceRunFixture(t),a=x.recordVoice();let reads=0;
  function opaque(m){
    const p=m.elements[0].pttElement;
    Object.assign(p,{fileBizId:'PRIVATE_TOKEN',storeID:9812345,import_rich_media_context:new Uint8Array([1]),
      debugInfo:{extra:'PRIVATE_PATH'},downloadUrl:'https://invalid.example/PRIVATE',otherBusinessInfo:{}});
    Object.defineProperty(p.otherBusinessInfo,'aiVoiceType',{get(){reads++;throw Error('must not read');}});
  }
  opaque(a);
  const manual=structuredClone(a);manual.elements[0].pttElement.isInApplicationDataPath=true;
  Object.defineProperty(manual.elements[0].pttElement.otherBusinessInfo,'aiVoiceType',{get(){reads++;throw Error('must not read');}});
  x.recv(a);x.manual(manual);x.ack('manual-callback');x.update(a,'苹果香蕉');
  assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
  const b=x.recordVoice(),expected=structuredClone(b.elements[0]);opaque(b);
  b.elements[0].pttElement.isInApplicationDataPath=true;
  const id=await x.submit(b,expected);x.ack(id);x.update(b,'蓝天白云');await waitTurn();
  const summary=(await x.status()).autoSummary;assert.equal(summary.voice.verified,true);assert.equal(reads,0);
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  assert.ok(logs.some(row=>row.code==='manual_skip_fileBizId_string'));
  assert.doesNotMatch(JSON.stringify([summary,logs,x.outbound]),/PRIVATE_TOKEN|9812345|PRIVATE_PATH|invalid\.example|debugInfo|downloadUrl/);
  assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);
});

test('native voice stops before granting a request on extension type drift or an unsafe replacement during cache refresh',async t=>{
  for(const change of ['type','refresh']){
    const x=await voiceRunFixture(t),a=x.recordVoice();
    const extend=m=>Object.assign(m.elements[0].pttElement,{isInApplicationDataPath:true,import_rich_media_context:null});
    extend(a);
    x.recv(a);x.manual(a);x.ack('manual-callback');x.update(a,'苹果香蕉');
    assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
    const b=x.recordVoice();extend(b);
    if(change==='type')b.elements[0].pttElement.isInApplicationDataPath=1;
    x.recv(b);assert.equal((await x.status()).workbench.auto.voice.phase,'wait_cache');
    if(change==='refresh') {
      const bad=structuredClone(b);bad.elements[0].pttElement.import_rich_media_context={token:'PRIVATE_TOKEN'};
      x.push('onActiveMsgInfoUpdate',{msgList:[bad]});
    }
    await untilAuto(()=>x.wc.send===x.original,'schema mismatch must stop before claim');
    const s=(await x.status()).autoSummary.voice;assert.equal(s.reason,'native_metadata_changed');
    assert.equal(s.submitted,0);assert.equal(x.notices().length,0);assert.equal(x.outbound.length,0);assert.equal(x.calls.length,0);
  }
});

test('native voice recognizes QQ Error and message + stack accessor immediately; no stack execution, raw logs, retry or late success',async t=>{
  let reads=0;
  const opaque={message:'PRIVATE_CALLBACK this should never leave the process'};
  Object.defineProperty(opaque,'stack',{get(){reads++;throw Error('do not access');}});
  const noMessage=new Error();Object.defineProperty(noMessage,'message',{get(){reads++;throw Error('do not access');}});
  for(const [packet,reason,field] of [
    [opaque,'native_exception'],[noMessage,'native_exception'],
    [new TypeError('Expected argument msgElement.pttElement.fileBizId PRIVATE_CALLBACK'),'native_argument','fileBizId'],
    [new Error('missing store_id PRIVATE_CALLBACK'),'native_missing','storeID'],
    [{result:0,error:new Error('missing otherBusinessInfo PRIVATE_CALLBACK')},'native_missing','otherBusinessInfo'],
    [[new Error('ENOENT PRIVATE_FILE.amr')],'native_file']
  ]) {
    const x=await voiceRunFixture(t);await x.manualPass();const m=x.recordVoice(),id=await x.submit(m);
    voiceResponse(x,'not-this-voice',opaque);assert.equal((await x.status()).workbench.auto.voice.phase,'converting');
    voiceResponse(x,id,packet);assert.equal(x.wc.send,x.original);x.ack(id);x.update(m,'蓝天白云');await waitTurn();
    const summary=(await x.status()).autoSummary;const v=summary.voice;
    assert.equal(v.reason,reason);assert.equal(v.verified,false);assert.equal(v.submitted,1);assert.equal(v.converted,0);
    const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
    assert.ok(!logs.some(r=>['wait_callback','auto_callback_zero','passed'].includes(r.code)));
    if(field)assert.ok(logs.some(r=>r.code==='auto_error_field_'+field));
    assert.doesNotMatch(JSON.stringify([summary,logs]),/PRIVATE|\.amr|蓝天|do not access|should never|Expected argument/);
    assert.equal(reads,0);assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);
  }
});

test('native voice does not arm a trial after an exception on manual calibration, even when a zero arrives later',async t=>{
  const x=await voiceRunFixture(t);const m=x.recordVoice();x.recv(m);x.manual(m);
  voiceResponse(x,'manual-callback',new Error('PRIVATE_CALLBACK'));x.ack('manual-callback');x.update(m,'苹果香蕉');await waitTurn();
  const s=await x.status();assert.equal(s.autoSummary.voice.reason,'native_exception');assert.equal(s.workbench.voiceProof,undefined);
  assert.equal(x.notices().length,0);assert.equal(x.outbound.length,0);assert.equal(x.calls.length,0);
});


test('native voice declines a trial recorded in a previous second before confirmation, then accepts a new recording',async t=>{
  t.mock.timers.enable({apis:['setTimeout','Date'],now:Date.now()});
  const x=await voiceRunFixture(t,true,n=>t.mock.timers.tick(n)),a=x.recordVoice();
  x.recv(a);x.manual(a);x.ack('manual-callback');x.update(a,'苹果香蕉');
  const old=x.recordVoice();t.mock.timers.tick(1100);
  assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
  x.recv(old);assert.equal((await x.status()).workbench.auto.voice.phase,'wait_trial');assert.equal(x.notices().length,0);
  const fresh=x.recordVoice();const id=await x.submit(fresh);x.ack(id);x.update(fresh,'蓝天白云');await waitTurn();
  assert.equal((await x.status()).autoSummary.voice.verified,true);assert.equal(x.outbound.length,1);
});


// Match the QQ 9.9.38 PTT schema without keeping real recordings or activity.
const voiceExtras=(m,storeID,aiVoiceInfo,aiVoiceType=0)=>Object.assign(m.elements[0].pttElement,{
  isInApplicationDataPath:null,fileBizId:null,import_rich_media_context:null,storeID,
  otherBusinessInfo:{aiVoiceInfo,aiVoiceType}
});

test('native voice QQ 9.9.38 preserves all five calibrated extensions, including a nonzero store and nullable aiVoiceInfo',async t=>{
  const x=await voiceRunFixture(t),a=x.recordVoice();voiceExtras(a,1,null,0);
  x.recv(a);x.manual(a);x.ack('manual-callback');x.update(a,'苹果，香蕉。');
  assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
  const b=x.recordVoice();voiceExtras(b,2,null,1);x.recv(b);
  const latest=structuredClone(b);voiceExtras(latest,3,null,2);
  x.push('onActiveMsgInfoUpdate',{msgList:[latest]});await x.awaitGrant();
  const id=await x.submit(b,latest.elements[0]);x.ack(id);x.update(b,'蓝天白云');await waitTurn();
  const summary=(await x.status()).autoSummary;assert.equal(summary.voice.verified,true);
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  for(const code of ['manual_ext_storeID_store_number','manual_ext_otherBusinessInfo_info_null','trial_ptt_applied_5','auto_wire','passed'])
    assert.equal(logs.filter(r=>r.code===code).length,1,code);
  assert.ok(!logs.some(r=>r.code?.startsWith('manual_skip_') || r.code?.startsWith('manual_excluded_')));
  assert.doesNotMatch(JSON.stringify([summary,logs]),/PRIVATE_FILE|\.amr|蓝天|苹果/);
  assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);assert.equal(x.ready().length,0);
});

test('native voice can pair delayed sample metadata only with the correct recording before manual submission',async t=>{
  const x=await voiceRunFixture(t),a=x.recordVoice();x.recv(a);
  const manual=structuredClone(a);voiceExtras(manual,0,{groupCode:'0',voiceTimbreID:'',text:''});
  const wrong=structuredClone(manual);wrong.elements[0].pttElement.fileUuid='wrong';
  x.push('onActiveMsgInfoUpdate',{msgList:[wrong,{...manual,senderUid:A},{...manual,peerUid:'123456789'}]});
  let logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  assert.ok(!logs.some(r=>r.code==='manual_metadata_refresh'));
  x.push('onActiveMsgInfoUpdate',{msgList:[manual]});x.manual(manual);x.ack('manual-callback');x.update(manual,'苹果香蕉');
  assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
  const b=x.recordVoice();voiceExtras(b,1,{groupCode:TEST_GROUP,voiceTimbreID:'0',text:''},2);
  const id=await x.submit(b);x.ack(id);x.update(b,'蓝天白云');await waitTurn();
  assert.equal((await x.status()).autoSummary.voice.verified,true);
  logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  for(const code of ['manual_metadata_refresh','manual_ext_otherBusinessInfo_info_record','trial_ptt_applied_5'])
    assert.equal(logs.filter(r=>r.code===code).length,1,code);
  assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);
});

test('native voice rejects foreign, active or accessor-backed business data and unbounded store selectors before a grant',async t=>{
  t.mock.timers.enable({apis:['setTimeout','Date'],now:Date.now()});let reads=0;
  const inactive=()=>({groupCode:'0',voiceTimbreID:'',text:''});
  for(const change of [
    p=>p.storeID=9812345,p=>p.storeID='1',p=>p.storeID=1.5,
    (_,i)=>i.groupCode='99887766',(_,i)=>i.text='PRIVATE_TRANSCRIPT',(_,i)=>i.voiceTimbreID='PRIVATE_ID',
    (_,i)=>i.newField='PRIVATE_TOKEN',(_,i)=>i.groupCode=0,
    (_,i)=>Object.defineProperty(i,'text',{get(){reads++;throw Error('not allowed');}}),
    p=>p.otherBusinessInfo.aiVoiceInfo=null,p=>p.otherBusinessInfo.extra={value:0}
  ]) {
    const x=await voiceRunFixture(t,true,n=>t.mock.timers.tick(n)),a=x.recordVoice();voiceExtras(a,1,inactive());
    x.recv(a);x.manual(a);x.ack('manual-callback');x.update(a,'苹果香蕉');
    assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
    const b=x.recordVoice(),info=inactive();change(voiceExtras(b,2,info),info);x.recv(b);
    for(let i=0;i<25 && x.wc.send!==x.original;i++) {await new Promise(resolve=>wallTimeout(resolve,5));t.mock.timers.tick(210);}
    const summary=(await x.status()).autoSummary;assert.equal(summary.voice.reason,'native_metadata_changed');
    assert.equal(summary.voice.submitted,0);assert.equal(x.outbound.length,0);assert.equal(x.calls.length,0);assert.equal(reads,0);
    const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
    assert.doesNotMatch(JSON.stringify([summary,logs]),/PRIVATE_|99887766|9812345|not allowed/);
  }
});

test('native voice manual-only business shape does not authorize a nested object on a later recording',async t=>{
  const x=await voiceRunFixture(t),a=x.recordVoice();x.recv(a);
  const forged=structuredClone(a);voiceExtras(forged,2,null);x.manual(forged);x.ack('manual-callback');x.update(a,'苹果香蕉');
  assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
  const b=x.recordVoice(),expected=structuredClone(b.elements[0]);voiceExtras(b,3,null);
  const id=await x.submit(b,expected);voiceResponse(x,id,new Error('Missing other_business_info'));await waitTurn();
  const logs=(await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0})).logs.rows;
  for(const code of ['manual_storeID_unpaired','manual_otherBusinessInfo_unpaired','auto_error_field_otherBusinessInfo'])
    assert.ok(logs.some(r=>r.code===code),code);
  assert.equal((await x.status()).autoSummary.voice.reason,'native_missing');assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);
});


const voiceProfileFile=(x,uid=A)=>path.join(path.dirname(x.f.own(uid)),'voice-calibration-v1.json');
const voiceProfileHost='9.9.38-55173';

test('native voice saved self-test skips both sentences on live startup; first new question reaches Pi only after callback and text',async t=>{
  const x=await voiceRunFixture(t);assert.equal((await x.status()).automaticPolicy.voiceCalibration,'new');
  await x.trialPass();const idle=await x.status();assert.equal(idle.autoSummary.voice.saved,true);
  assert.equal(idle.automaticPolicy.voiceCalibration,'ready');assert.equal(x.calls.length,0);
  const file=voiceProfileFile(x),raw=fs.readFileSync(file,'utf8');
  assert.doesNotMatch(raw,/u_Fixture|PRIVATE_FILE|1234567890|\.amr|苹果|香蕉|蓝天|白云|manual-callback|Tencent Files|msgId|senderUid|callbackId|nonce/);
  const {createVoiceProfiles}=await import('../src/voice-calibration.js');
  const disk=createConnectionStore({dataRoot:x.f.root});
  assert.equal(createVoiceProfiles(disk,voiceProfileHost).load(A).state,'ready');
  assert.equal(createVoiceProfiles(disk,'9.9.38-55174').load(A).state,'stale');
  assert.equal(createVoiceProfiles(disk,'9.9.38').load(A).state,'unavailable');
  assert.equal(createVoiceProfiles(disk,voiceProfileHost).load(B).state,'new');
  assert.equal((await x.start({options:{...voiceLiveOpts.options,voiceCalibration:true}})).code,'V2_TOOLING_INVALID');
  await x.calibrate(voiceLiveOpts);const live=(await x.status()).workbench;
  assert.equal(live.auto.voice.phase,'active');assert.equal(live.auto.voice.restored,true);assert.equal(live.voiceProof,undefined);
  assert.equal(x.calls.length,0);assert.equal(x.outbound.length,1);
  const m=x.recordVoice('u_NewSpeaker');const id=await x.submit(m);x.update(m,'小鲸鱼，一加一等于多少？');
  await waitTurn();assert.equal(x.calls.length,0);x.ack(id);const answer=await nextClaim(x,1);
  assert.equal(x.calls.length,1);assert.match(x.calls[0].messages.at(-1).content,/一加一/);
  assert.doesNotMatch(JSON.stringify(x.calls),/苹果香蕉|蓝天白云|PRIVATE_FILE|\.amr|folderKey/);
  x.ack(answer.callbackId);x.echo(x.record(answer.text,A,{msgId:answer.msgId}));await waitTurn();
  assert.equal((await x.status()).workbench.auto.sent,1);
  assert.equal(fs.readFileSync(file,'utf8'),raw);
});

test('native voice saved calibration never grants automatic access, never bypasses a fresh self-test and is isolated by UID',async t=>{
  const x=await voiceRunFixture(t);await x.trialPass();const file=voiceProfileFile(x),old=fs.readFileSync(file,'utf8');
  await x.calibrate();assert.equal(x.claimVoice(),undefined);x.recv(x.recordVoice());assert.equal(x.notices().length,1);
  await x.host.invoke('stopReception',x.event,x.auth);
  await x.calibrate(voiceTestOpts);assert.equal((await x.status()).workbench.auto.voice.phase,'wait_sample');
  const a=x.recordVoice();x.recv(a);x.manual(a);x.ack('manual-callback');x.update(a,'一加一等于多少');await waitTurn();
  assert.equal((await x.status()).autoSummary.voice.reason,'wrong_sample');assert.equal(fs.readFileSync(file,'utf8'),old);
  x.f.store.saveV2Tooling(A,DEFAULT_V2_TOOLING);
  assert.equal((await x.start(voiceLiveOpts)).code,'PI_TOOL_NOT_ALLOWED');
  x.host.login(B);assert.equal((await x.status()).automaticPolicy.voiceCalibration,'new');
  assert.equal((await x.start(voiceLiveOpts)).code,'CONNECTION_SESSION_CHANGED');
  const other=voiceProfileFile(x,B);fs.mkdirSync(path.dirname(other),{recursive:true});fs.writeFileSync(other,old);
  assert.equal((await x.status()).automaticPolicy.voiceCalibration,'stale');assert.equal(x.calls.length,0);
  x.host.login(A);assert.equal((await x.status()).automaticPolicy.voiceCalibration,'ready');
});

test('native voice saved schema rejects stale, tampered or linked records and repairs malformed JSON only on verified self-test',async t=>{
  const x=await voiceRunFixture(t);await x.trialPass();const file=voiceProfileFile(x),raw=fs.readFileSync(file,'utf8');
  const {createVoiceProfiles}=await import('../src/voice-calibration.js');const cache=createVoiceProfiles(x.f.store,voiceProfileHost);
  const check=cache.load(A).check;
  for(const patch of [d=>d.build='9.9.39-00001',d=>d.group='12345',d=>d.protocol='other',d=>d.shape.guildId='other',
    d=>d.shape.folderKey='0'.repeat(64),d=>d.shape.extensions=[['filePath','view',null]],d=>d.shape.peerUid='other']){
    const copy=JSON.parse(raw);patch(copy);fs.writeFileSync(file,JSON.stringify(copy));assert.equal(cache.load(A).state,'stale');
  }
  fs.writeFileSync(file,raw);assert.equal(cache.invalidate(A,'outdated'),false);
  fs.linkSync(file,file+'.copy');assert.equal(cache.load(A).state,'stale');
  assert.throws(()=>x.f.store.saveVoiceCalibration(A,{}));assert.equal(fs.readFileSync(file+'.copy','utf8'),raw);fs.unlinkSync(file+'.copy');
  fs.writeFileSync(file,'{bad json');assert.equal((await x.status()).automaticPolicy.voiceCalibration,'stale');
  await x.calibrate(voiceTestOpts);await x.trialPass();assert.equal(cache.load(A).check,check);assert.equal(x.calls.length,0);
});

test('native voice saved calibration rejects a different account media directory, but not the next calendar month',async t=>{
  const x=await voiceRunFixture(t);await x.trialPass();await x.calibrate(voiceLiveOpts);
  function inFolder(account,month){const m=x.recordVoice(),p=m.elements[0].pttElement;
    const folder=path.join(x.root,account,'nt_qq','nt_data','Ptt',month,'Ori');fs.mkdirSync(folder,{recursive:true});
    p.filePath=path.join(folder,p.fileName);fs.writeFileSync(p.filePath,Buffer.alloc(1500));return m;}
  const ok=inFolder('1234567890','2027-01');const id=await x.submit(ok);x.ack(id);x.update(ok,'蓝天白云');await waitTurn();
  assert.equal((await x.status()).workbench.auto.voice.converted,1);assert.equal(x.calls.length,0);
  const other=inFolder('9876543210','2027-01');x.recv(other);await waitTurn();
  const s=await x.status();assert.equal(s.workbench.auto.voice.reason,'ptt_folder_changed');assert.equal(s.workbench.auto.voice.needsCalibration,true);
  assert.equal(s.automaticPolicy.voiceCalibration,'stale');assert.equal(x.outbound.length,2);assert.equal(x.calls.length,0);
});

test('native voice saved schema restores the five calibrated field types and invalidates incompatible QQ requests without resubmission',async t=>{
  const x=await voiceRunFixture(t),a=x.recordVoice();voiceExtras(a,1,null);
  x.recv(a);x.manual(a);x.ack('manual-callback');x.update(a,'苹果香蕉');
  assert.equal((await x.approve((await x.status()).workbench.voiceProof)).ok,true);
  assert.equal(fs.existsSync(voiceProfileFile(x)),false);
  const b=x.recordVoice();voiceExtras(b,2,null);const cb=await x.submit(b);x.ack(cb);x.update(b,'蓝天白云');await waitTurn();
  assert.equal((await x.status()).automaticPolicy.voiceCalibration,'ready');await x.calibrate(voiceLiveOpts);
  const m=x.recordVoice();voiceExtras(m,3,null);const id=await x.submit(m);voiceResponse(x,id,new Error('Missing other_business_info'));await waitTurn();
  const status=await x.status();assert.equal(status.automaticPolicy.voiceCalibration,'stale');assert.equal(status.workbench.auto.voice.needsCalibration,true);
  assert.equal(x.outbound.length,2);assert.equal(x.calls.length,0);assert.equal(x.claimVoice(),undefined);
  await x.host.invoke('stopReception',x.event,x.auth);await x.calibrate(voiceLiveOpts);
  assert.equal((await x.status()).workbench.auto.voice.phase,'wait_sample');
});


test('native voice saved calibration guards a pending claim if another instance invalidates the profile',async t=>{
  const x=await voiceRunFixture(t);await x.trialPass();await x.calibrate(voiceLiveOpts);
  const m=x.recordVoice();x.recv(m);await x.awaitGrant(2);
  const nonce=x.notices().at(-1)[2];const {createVoiceProfiles}=await import('../src/voice-calibration.js');
  const other=createVoiceProfiles(createConnectionStore({dataRoot:x.f.root}),voiceProfileHost);
  assert.equal(other.invalidate(A,other.load(A).check),true);
  assert.equal(await x.claimVoice()(x.route(x.wc),{nonce}),null);
  const s=await x.status();assert.equal(s.workbench.auto.voice.reason,'profile_changed');
  assert.equal(s.workbench.auto.voice.submitted,0);assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);
});

test('native voice live first calibration persists across a fresh login, not an old session or an expired 5 minute timer',async t=>{
  t.mock.timers.enable({apis:['setTimeout','Date'],now:Date.now()});
  const x=await voiceRunFixture(t,false,n=>t.mock.timers.tick(n));await x.trialPass();
  assert.equal((await x.status()).automaticPolicy.voiceCalibration,'ready');x.host.login(A);
  assert.equal((await x.start(voiceLiveOpts)).code,'CONNECTION_SESSION_CHANGED');
  x.auth.ticket=(await x.status()).ticket;await x.calibrate(voiceLiveOpts);t.mock.timers.tick(301000);
  const s=await x.status();assert.equal(s.workbench.auto.voice.phase,'active');assert.equal(s.workbench.auto.voice.restored,true);
  assert.equal(x.outbound.length,1);assert.equal(x.calls.length,0);
});

// End-to-end with the shipped sandbox preload, isolated synthetic QQ window,
// verified temporary media and a fake provider. No desktop/network interaction.
const stickerTest={options:{queue:false,tools:false,memory:false,stickers:true,stickerTest:true}};
const stickerLive={options:{queue:false,tools:false,memory:false,stickers:true}};
async function stickerFixture(t,responder,flags={}) {
  const {stickerDefaults}=await import('../src/sticker-library.js');
  const calls=[],wire=[];
  const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAAXNSR0IArs4c6QAAAARnQU1BAACxjwv8YQUAAAAJcEhZcwAADsMAAA7DAcdvqGQAAAATSURBVBhXY2Bg+P+fAQ4aGP4DAB90A377lKv2AAAAAElFTkSuQmCC','base64');
  const jpeg=Buffer.from('ffd8ffc00011080002000203011100021100031100ffd9','hex');
  const nativeImage={createFromBuffer:()=>({isEmpty:()=>false,getSize:()=>({width:2,height:2}),toBitmap:()=>Buffer.alloc(16)}),createFromBitmap:()=>({toJPEG:()=>jpeg})};
  const x=await autoFixture(t,async(_,req)=>{const body=JSON.parse(req.body);calls.push(body);return responder?responder(body,calls.length):textReply('惊讶猫，难以置信');},undefined,{qqVersion:'9.9.38-55173',nativeImage});
  const {wc}=x;
  const config={...stickerDefaults,enabled:true,...flags};
  const action=(action,fields={},window=x.event)=>x.host.invoke('stickerAction',window,{...x.auth,action,...fields});
  assert.equal((await action('save',{config})).ok,true);
  const root=path.join(x.f.root,'Tencent Files','123456789','nt_qq','nt_data');
  const month=new Date(Date.now()+8*3600000).toISOString().slice(0,7);
  const row=(n,folder='Emoji')=>{
    const bytes=Buffer.from(png);bytes[30]=n;
    const md5=createHash('md5').update(bytes).digest('hex'),dir=folder==='Emoji'?path.join(root,'Emoji','original'):path.join(root,'Pic',month,'Ori');
    fs.mkdirSync(dir,{recursive:true});const emoPath=path.join(dir,md5+'.png');fs.writeFileSync(emoPath,bytes);
    return {md5,emoPath,emoId:n,resId:'PRIVATE_RES_'+n,desc:'表情'+n,isMarkFace:false,url:'https://private.invalid'};
  };
  const item=row(1),fresh=row(2,'Pic');
  const incoming=(p=fresh,patch={})=>x.record('',B,{elements:[{elementType:2,picElement:{md5HexStr:p.md5,sourcePath:p.emoPath,picSubType:1}}],...patch});
  const ipcRenderer=new EventEmitter();ipcRenderer.invoke=async(key,body)=>structuredClone(await wc.ipc.handlers.get(key)(x.route(wc),structuredClone(body)));
  ipcRenderer.send=(channel,...args)=>{const data=structuredClone(args);wire.push(data);wc.ipc.emit(channel,x.route(wc),...data);};
  const {runInNewContext}=await import('node:vm');runInNewContext(fs.readFileSync(new URL('../src/preload.js',import.meta.url),'utf8'),{
    Date,process:{isMainFrame:true},require:()=>({ipcRenderer,contextBridge:{exposeInMainWorld(){}}})});
  const notices=()=>x.frames.filter(r=>r[1]==='longhun-next:sticker-ready');
  async function dispatch(op){
    const n=wire.length;await untilAuto(()=>notices().length>n,'no invitation: '+op);
    const nonce=notices()[n][2],f=ipcRenderer.listeners('longhun-next:sticker-ready')[0];
    const claim=wc.ipc.handlers.get('longhun-next:claimSticker');
    assert.equal(claim(x.route(x.other),{nonce}),null);
    await f({senderId:1},nonce);await f({senderId:0},nonce);await f({senderId:0},nonce);
    assert.equal(wire.length,n+1);assert.equal(claim(x.route(wc),{nonce}),null);
    const [meta,frame]=wire[n];assert.equal(frame.cmdName,'nodeIKernelMsgService/'+op);
    return {body:frame.payload[0],id:meta.callbackId};
  }
  async function list(rows=[item]){const {id,body}=await dispatch('fetchFavEmojiList');voiceResponse(x,id,{result:0,emojiList:rows});await waitTurn();return body;}
  async function bind(opts=stickerTest){await x.calibrate(opts);await list();const s=(await x.status()).workbench.stickers;assert.equal(s.items.length,1);return s.items[0].id;}
  function echoSticker(req,r=item){x.echo(incoming(r,{senderUid:A,msgId:req.body.msgId}));}
  return {...x,action,config,row,item,fresh,incoming,calls,wire,notices,dispatch,list,bind,echoSticker};
}

test('stickers toolbox binds one group without a key, synchronizes, previews, annotates and confirms one real-shaped send',async t=>{
  const x=await stickerFixture(t);const id=await x.bind();assert.match(id,/^st_[a-f0-9]{20}$/);
  assert.equal(x.wc.ipc.handlers.has(x.claimName),false);x.recv(x.mention('请说话'));await waitTurn();assert.equal(x.calls.length,0);
  const status=await x.status();assert.doesNotMatch(JSON.stringify(status),/PRIVATE_RES|private\.invalid|Tencent Files|\.png/);
  assert.equal((await x.action('send',{id},view())).code,'STICKER_SESSION');
  assert.equal((await x.action('send',{id,group:'999'})).code,'CONNECTION_CONFIRM_REQUIRED');
  assert.match((await x.action('preview',{id})).preview,/^data:image\/jpeg;base64,/);
  assert.equal((await x.action('note',{id,note:'猫猫震惊'})).status,'noted');
  assert.equal((await x.status()).workbench.stickers.items[0].note,'猫猫震惊');
  const send=x.action('send',{id});const req=await x.dispatch('sendMsg');
  assert.equal(req.body.peer.peerUid,TEST_GROUP);assert.equal(req.body.msgElements[0].picElement.md5HexStr,x.item.md5);
  x.ack(req.id);x.echo(x.incoming(x.item,{senderUid:A,msgId:req.body.msgId,peerUid:'123456789'}));
  assert.equal((await x.status()).workbench.stickers.busy,true);x.echoSticker(req);
  assert.equal((await send).status,'sent_confirmed');assert.equal((await x.action('send',{id})).code,'STICKER_RATE');
  assert.equal(x.wire.length,2);assert.equal(x.f.store.readStickerBook(A).items[0].used,1);
  assert.equal(x.f.store.readStickerBook(B).items.length,0);assert.equal(x.f.decrypts.length,0);
  const audit=await x.host.invoke('readAudit',x.event,{ticket:x.auth.ticket,offset:0});
  assert.doesNotMatch(JSON.stringify(audit),/猫猫震惊|PRIVATE_RES|Tencent Files|st_[a-f0-9]{20}/);
});

test('stickers collection matches the current sender and actual QQ readback, never infers success from a zero alone',async t=>{
  for(const match of [true,false]){
    const x=await stickerFixture(t);await x.bind();x.recv(x.incoming(x.fresh,{peerUid:'23456789'}));
    assert.equal((await x.status()).workbench.stickers.candidates.length,0);
    const m=x.incoming();x.recv(m);x.recv(m);const candidates=(await x.status()).workbench.stickers.candidates;
    assert.equal(candidates.length,1);const id=candidates[0].id;
    const pending=x.action('collect',{id,note:'爆笑'});const req=await x.dispatch('addFavEmoji');
    assert.equal(req.body.req.emojiPath,x.fresh.emoPath);assert.equal(req.body.req.md5,x.fresh.md5);x.ack(req.id);
    const body=await x.list([x.item,x.row(match?2:3)]);assert.equal(body.forceRefresh,true);
    const result=await pending;
    if(match){assert.equal(result.status,'collected');assert.equal(x.f.store.readStickerBook(A).items[0].note,'爆笑');}
    else {assert.equal(result.code,'STICKER_NO_READBACK');assert.equal(x.f.store.readStickerBook(A).items.length,0);}
    assert.equal((await x.action('collect',{id,note:''})).code,'STICKER_GONE');assert.equal(x.wire.length,3);
  }
});

test('stickers official remark requires matching manual sample, callback and list readback before a bound write',async t=>{
  const x=await stickerFixture(t);const id=await x.bind();assert.equal((await x.action('remark',{id,note:'标签'})).code,'STICKER_REMARK_SETUP');
  const pending=x.action('learn',{id});await waitTurn();const cb='manual-tag';
  x.wc.ipc.emit('RM_IPCFROM_RENDERER'+x.wc.id,x.route(x.wc),{type:'request',callbackId:cb,eventName:'ntApi',peerId:x.wc.id},
    {cmdName:'nodeIKernelMsgService/modifyFavEmojiDesc',cmdType:'invoke',payload:[{req:{emojiId:x.item.emoId,md5:x.item.md5,resId:x.item.resId,desc:'喜悦'}},undefined]});
  x.ack(cb);await x.list([{...x.item,desc:'喜悦'}]);assert.equal((await pending).status,'remark_calibrated');
  const write=x.action('remark',{id,note:'惊喜'});const req=await x.dispatch('modifyFavEmojiDesc');assert.equal(req.body.req.desc,'惊喜');
  x.ack(req.id);await x.list([{...x.item,desc:'惊喜'}]);assert.equal((await write).status,'remark_confirmed');
  assert.equal(x.f.store.readStickerFormat(B),null);assert.equal(x.calls.length,0);
});

test('stickers file mismatch, wrong picture echo and account change cannot authorize a send or retry',async t=>{
  const x=await stickerFixture(t);const id=await x.bind();const wrong=x.action('send',{id});const req=await x.dispatch('sendMsg');
  x.ack(req.id);x.echoSticker(req,x.fresh);assert.equal((await wrong).code,'STICKER_ECHO_MISMATCH');
  fs.writeFileSync(x.item.emoPath,Buffer.alloc(124));assert.equal((await x.action('send',{id})).code,'STICKER_DIGEST');
  const pending=x.action('sync');await x.dispatch('fetchFavEmojiList');x.host.login(B);assert.equal((await pending).ok,false);
  assert.equal(x.wc.ipc.handlers.has('longhun-next:claimSticker'),false);assert.equal((await x.status()).workbench.stickers,undefined);
  assert.equal(x.wire.length,3);
});

test('stickers Pi lists then selects one candidate, emitting no extra text for a solo reply',async t=>{
  let id;const x=await stickerFixture(t,(_req,n)=>n===1?toolReply('qq_list_stickers',{query:'表情'}):n===2?toolReply('qq_send_sticker',{id},'select_2'):textReply('【仅表情】'),{send:true,solo:true});
  enableExtended(x,{});id=await x.bind(stickerLive);x.recv(x.mention('来个表情'));const out=await x.dispatch('sendMsg');
  x.echoSticker(out);x.ack(out.id);await waitTurn();assert.equal(x.calls.length,3);assert.equal(x.ready().length,0);
  assert.equal((await x.status()).workbench.auto.sent,1);assert.doesNotMatch(JSON.stringify(x.calls),/PRIVATE_RES|Tencent Files|\.png|private\.invalid/);
  for (const { messages } of x.calls) {
    const catalogue = messages.find(m => m.role === 'user' && m.content.startsWith('[收藏表情候选'));
    assert.ok(catalogue);
    const [candidate] = JSON.parse(catalogue.content.split('\n')[1]);
    assert.equal(candidate.id, id);
    assert.equal(candidate.label, '表情1');
    assert.doesNotMatch(JSON.stringify(messages.filter(m => m.role === 'system')), /表情1|st_[a-f0-9]{20}/);
  }
});

test('stickers Agent image access uses a bounded JPEG and no plaintext cache path, settings suggestion is a draft only',async t=>{
  let id;const x=await stickerFixture(t,(_req,n)=>n===1?toolReply('qq_get_sticker_image',{id}):textReply('惊讶猫'),{vision:true});
  enableExtended(x,{});id=await x.bind(stickerLive);x.recv(x.mention('这是啥图'));await nextClaim(x,1);
  assert.match(x.calls[1].messages.at(-1).content[1].image_url.url,/^data:image\/jpeg/);assert.equal(x.wire.length,1);
  const y=await stickerFixture(t);y.configure();const item=await y.bind();const r=await y.action('suggest',{id:item});
  assert.equal(r.note,'惊讶猫，难以置信');assert.equal(y.f.store.readStickerBook(A).items.length,0);assert.equal(y.calls.length,1);
});

test('stickers Pi can collect only the triggering picture, using its own note with no path or media IDs in the model tool',async t=>{
  const x=await stickerFixture(t,(_req,n)=>n===1?toolReply('qq_collect_sticker',{note:'开心，庆祝'}):textReply('可爱！'),{collect:true,notes:true});
  enableExtended(x,{getImages:true});await x.bind({options:{...stickerLive.options,pictures:true}});
  const m=x.incoming();m.elements.unshift({elementType:1,textElement:{atType:2,atNtUid:A,content:'@机器人'}});x.recv(m);
  const add=await x.dispatch('addFavEmoji');assert.equal(add.body.req.md5,x.fresh.md5);x.ack(add.id);await x.list([x.row(2),x.item]);
  await nextClaim(x,1);assert.equal(x.calls.length,2);assert.deepEqual(x.calls[0].tools.map(t=>t.function.name),['qq_collect_sticker']);
  assert.equal(x.f.store.readStickerBook(A).items[0].note,'开心，庆祝');assert.doesNotMatch(JSON.stringify(x.calls),/PRIVATE_RES|Tencent Files|\.png|private\.invalid/);
});

test('stickers Pi sends a caption before its sticker; no native image submission without a confirmed caption',async t=>{
  let id;const x=await stickerFixture(t,(_req,n)=>n===1?toolReply('qq_send_sticker',{id}):textReply('就这个！'),{send:true});
  enableExtended(x,{});id=await x.bind(stickerLive);x.recv(x.mention('来张图'));const answer=await nextClaim(x,1);
  assert.equal(x.wire.length,1);assert.equal(answer.text,'就这个！');x.ack(answer.callbackId);await waitTurn();assert.equal(x.notices().length,1);
  x.echo(x.record(answer.text,A,{msgId:answer.msgId}));const req=await x.dispatch('sendMsg');
  x.ack(req.id);x.echoSticker(req);await waitTurn();assert.equal((await x.status()).workbench.auto.sent,2);
});

test('stickers opt-in and toolbox cannot hijack another mode, submit arbitrary payloads or expose unrequested tools',async t=>{
  const no=await autoFixture(t,undefined,undefined,{qqVersion:'9.9.38-55173'});
  assert.equal((await no.start(stickerTest)).code,'STICKER_SESSION');
  const x=await stickerFixture(t,()=>textReply('你好'));enableExtended(x,{});
  for(const patch of [{tools:true},{ordinary:true},{voice:true},{pictures:true},{queue:true},{memory:true},{voiceTest:true},{stickers:false}]){
    assert.equal((await x.start({options:{...stickerTest.options,...patch}})).code,'V2_TOOLING_INVALID');
  }
  assert.equal((await x.action('save',{config:{...x.config,sendMinute:100}})).code,'STICKER_INVALID');
  const id=await x.bind(stickerLive);assert.equal((await x.action('send',{id,body:{}})).code,'CONNECTION_CONFIRM_REQUIRED');
  assert.equal((await x.action('gallery',{ids:[id,id]})).code,'STICKER_INVALID');
  const page=await x.action('gallery',{ids:[id]});assert.equal(page.images[0].id,id);assert.match(page.images[0].url,/^data:image\/jpeg/);
  x.recv(x.mention('聊一聊'));await nextClaim(x,1);
  assert.deepEqual(x.calls[0].tools.map(t=>t.function.name),['qq_list_stickers']);
});

test('stickers Agent can label a listed favorite without mutating the QQ remark or transmitting an identifier to another account',async t=>{
  let id;const x=await stickerFixture(t,(_req,n)=>n===1?toolReply('qq_sticker_note',{id,note:'高兴，庆祝'}):textReply('记下了'),{notes:true});
  enableExtended(x,{});id=await x.bind(stickerLive);x.recv(x.mention('记个标签'));await nextClaim(x,1);
  const status=await x.status();assert.equal(status.workbench.stickers.items[0].note,'高兴，庆祝');
  assert.equal(status.workbench.stickers.items[0].remark,'表情1');assert.equal(x.wire.length,1);
  x.host.login(B);assert.equal((await x.status()).workbench.stickers,undefined);assert.equal(x.f.store.readStickerBook(B).items.length,0);
});

test('stickers reject mutated cache at grant time without submitting or allowing another claim',async t=>{
  const x=await stickerFixture(t);const id=await x.bind();const pending=x.action('send',{id});
  await untilAuto(()=>x.notices().length===2,'grant not offered');const nonce=x.notices()[1][2];fs.writeFileSync(x.item.emoPath,Buffer.alloc(300));
  const claim=x.wc.ipc.handlers.get('longhun-next:claimSticker');assert.equal(await claim(x.route(x.wc),{nonce}),null);
  assert.equal((await pending).code,'STICKER_CACHE');assert.equal(claim(x.route(x.wc),{nonce}),null);assert.equal(x.wire.length,1);
});

test('stickers QQ recoding requires an unambiguous new resource from the callback and a fresh membership read',async t=>{
  const x=await stickerFixture(t);await x.bind();x.recv(x.incoming());const id=(await x.status()).workbench.stickers.candidates[0].id;
  const add=x.action('collect',{id,note:'转码后绑定'});const req=await x.dispatch('addFavEmoji');const recoded=x.row(4);
  voiceResponse(x,req.id,{result:0,resId:recoded.resId});await x.list([x.item,recoded]);assert.equal((await add).status,'collected');
  assert.equal((await x.status()).workbench.stickers.items[1].note,'转码后绑定');
  x.recv(x.incoming());const item=(await x.status()).workbench.stickers.candidates[0];assert.equal(item.duplicate,true);
  assert.equal((await x.action('collect',{id:item.id,note:''})).status,'duplicate');assert.equal(x.wire.length,3);
});

test('stickers actual list pages never mix accounts or echo success on an error packet',async t=>{
  const x=await stickerFixture(t);await x.bind();const all=Array.from({length:100},(_,i)=>({...x.item,md5:String(i+1).padStart(32,'0'),resId:'res-'+i}));
  const a=x.action('sync');await x.list(all);assert.equal((await a).status,'synced');
  const p=x.action('more');const page=await x.list([x.item]);assert.equal(page.resId,'res-99');assert.equal((await p).status,'synced');
  const bad=x.action('sync');await x.list([{...x.item,emoPath:x.item.emoPath.replace('123456789','234567891')}]);assert.equal((await bad).code,'STICKER_ACCOUNT');
  const reset=x.action('sync');const req=await x.dispatch('fetchFavEmojiList');voiceResponse(x,req.id,{result:0,errCode:1,rows:[x.item]});assert.equal((await reset).code,'STICKER_REJECTED');
  assert.equal((await x.status()).workbench.stickers.items.length,101);
});

test('stickers one-window toolbox acceptance checks all local receipts, refuses a missing echo and cannot certify remote delivery',async t=>{
  const {evaluateStickerRun}=await import('../scripts/verify-sticker-run.mjs');
  const {readRun}=await import('../scripts/verify-auto-run.mjs');
  const x=await stickerFixture(t), id=await x.bind();
  assert.equal((await x.action('preview',{id})).ok,true);assert.equal((await x.action('note',{id,note:'惊喜'})).ok,true);
  const send=x.action('send',{id});const output=await x.dispatch('sendMsg');x.echoSticker(output);x.ack(output.id);assert.equal((await send).ok,true);
  x.recv(x.incoming());const incoming=(await x.status()).workbench.stickers.candidates[0].id;
  const add=x.action('collect',{id:incoming,note:'测试'});const c=await x.dispatch('addFavEmoji');x.ack(c.id);const second=x.row(2);await x.list([second,x.item]);assert.equal((await add).status,'collected');
  const target=(await x.status()).workbench.stickers.items[0].id;
  const learn=x.action('learn',{id:target});await waitTurn();
  x.wc.ipc.emit('RM_IPCFROM_RENDERER'+x.wc.id,x.route(x.wc),{type:'request',callbackId:'tag',eventName:'ntApi',peerId:x.wc.id},
    {cmdName:'nodeIKernelMsgService/modifyFavEmojiDesc',cmdType:'invoke',payload:[{req:{emojiId:second.emoId,md5:second.md5,resId:second.resId,desc:'猫咪'}},undefined]});
  x.ack('tag');await x.list([{...second,desc:'猫咪'},x.item]);assert.equal((await learn).status,'remark_calibrated');
  const edit=x.action('remark',{id:target,note:'测试猫'});const r=await x.dispatch('modifyFavEmojiDesc');x.ack(r.id);
  await x.list([{...second,desc:'测试猫'},x.item]);assert.equal((await edit).status,'remark_confirmed');
  await x.host.invoke('stopReception',x.event,x.auth);assert.equal(x.calls.length,0);
  const dir=x.f.store.auditLocation(A),files=fs.readdirSync(dir).filter(n=>n.endsWith('.jsonl')).sort().map(n=>path.join(dir,n));
  const base=readRun(files);assert.ok(base.versionMatched&&base.stickerTest&&base.closed&&!base.errors&&!base.anomalies);
  const rows=files.flatMap(f=>fs.readFileSync(f,'utf8').trim().split('\n').map(line=>JSON.parse(line)));
  const report=evaluateStickerRun(rows);assert.equal(report.localToolboxReceipts,true,JSON.stringify(report));assert.equal(report.recipientVerified,false);
  for(const k of ['wire_list','ack_send','echo_send','wire_collect','ack_learn','wire_remark','remark_confirmed'])
    assert.equal(evaluateStickerRun(rows.filter(r=>r.code!==k)).localToolboxReceipts,false,k);
  for(const altered of [
    rows.map(r=>r.operation==='autoRun'?{...r,code:r.code.replace(/_st$/,'_stk')}:r),
    rows.map(r=>r.operation==='autoStopped'?{...r,code:'cancelled'}:r),
    rows.map(r=>r.code==='echo_send'?{...r,at:'invalid'}:r)
  ])assert.equal(evaluateStickerRun(altered).localToolboxReceipts,false);
  const cli=fileURLToPath(new URL('../scripts/verify-sticker-run.mjs',import.meta.url));
  const check=()=>spawnSync(process.execPath,[cli,...files],{encoding:'utf8',timeout:15000});
  const verified=check();
  assert.equal(verified.status,0,verified.stderr||verified.stdout);
  const receipt=JSON.parse(verified.stdout);
  assert.equal(receipt.localToolboxReceipts,true);
  assert.equal(receipt.recipientVerified,false);
  assert.deepEqual(receipt.hashes,base.hashes);
  // Remove only the synthetic echo from this test's disposable audit stream.
  for(const file of files){
    const lines=fs.readFileSync(file,'utf8').split('\n').filter(line=>line.trim()&&JSON.parse(line).code!=='echo_send');
    fs.writeFileSync(file,lines.join('\n')+'\n');
  }
  const incomplete=check();
  assert.equal(incomplete.status,1,incomplete.stderr||incomplete.stdout);
  assert.equal(JSON.parse(incomplete.stdout).localToolboxReceipts,false);
});
