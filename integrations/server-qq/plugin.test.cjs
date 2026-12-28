'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const { EventEmitter } = require('node:events');
const source = fs.readFileSync(require.resolve('./plugin.cjs'), 'utf8');
const self = 'u_FakeAccount', peer = 'u_OtherMember', now = 1800000000;
const turn = () => new Promise(resolve => setImmediate(resolve));
const frame = (...records) => ({ cmdName: 'nodeIKernelMsgListener/onRecvMsg', payload: { msgList: records } });
const session = uid => ({ cmdName: 'nodeIKernelSessionListener/onSessionInitComplete', payload: { uid } });
const record = (msgId, extra = {}) => ({
  senderUid: peer, chatType: 2, peerUid: '12345678', msgId, msgTime: now,
  elements: [{ elementType: 1, textElement: { content: '周六在北门集合。' } }], ...extra,
});

function windowWithId(id) {
  const calls = [], wc = new EventEmitter();
  wc.id = id;
  const original = wc.send = function(...args) {
    calls.push({ receiver: this, args });
    return 'original';
  };
  return { webContents: wc, original, calls, deliver: packet => wc.send('IPC_DOWN_' + id, {}, packet) };
}

function setup(t, { env, storage, replies } = {}) {
  const app = new EventEmitter(), initial = windowWithId(11), sockets = [], timeouts = new Set();
  let interval, offline = false, seconds = now;
  class MockSocket extends EventEmitter {
    constructor(path) {
      super();
      this.path = path;
      this.writes = [];
      this.closed = false;
      queueMicrotask(() => this.emit('connect'));
    }
    write(line) {
      this.writes.push(line);
      this.body = JSON.parse(line);
    }
    chunk(s) { this.emit('data', Buffer.from(s)); }
    ack(ok = true) { this.chunk(JSON.stringify({ ok, status: 'fixture' }) + '\n'); }
    destroy() { this.closed = true; this.emit('close'); }
  }
  const net = {
    createConnection({ path }) {
      if (offline) throw new Error('offline');
      const socket = new MockSocket(path);
      sockets.push(socket);
      return socket;
    },
  };
  const imports = {
    'node:net': net,
    './receiver.cjs': require('./receiver.cjs'),
    electron: { app, BrowserWindow: { getAllWindows: () => [initial] } },
  };
  let storageLoads = 0;
  if (storage) imports['node:fs/promises'] = storage;
  if (replies) imports['./reply.cjs'] = { createReplies: () => replies };
  const module = { exports: {} };
  vm.runInNewContext(source, {
    ...(env && { process: { env } }),
    module, require(name) {
      if (name === 'node:fs/promises') storageLoads++;
      assert.ok(Object.hasOwn(imports, name), 'Unexpected dependency');
      return imports[name];
    },
    queueMicrotask, Date: { now: () => seconds * 1000 },
    setTimeout(fn, ms) { const token = { fn, ms }; timeouts.add(token); return token; },
    clearTimeout(token) { timeouts.delete(token); },
    setInterval(fn, ms) { interval = { fn, ms }; return interval; },
    clearInterval(token) { if (interval === token) interval = null; },
  });
  const states = () => sockets.filter(s => s.body?.kind === 'state');
  const messages = () => sockets.filter(s => s.body?.kind === 'message');
  async function login() {
    await turn();
    states().at(-1).ack();
    module.exports.onLogin(self);
    await turn();
    states().at(-1).ack();
  }
  t.after(() => app.emit('before-quit'));
  return {
    initial, app, sockets, states, messages, login, timeouts, plugin: module.exports,
    pulse: () => interval, offline: v => { offline = v; }, advance: n => { seconds += n; },
    storageLoads: () => storageLoads,
  };
}

test('a single private reply stays on its inbound route, group intake is independent', async t => {
  const sent=[];
  const replies={ observe(){}, async prepare(wc,e){return async text=>sent.push([e.event_id,text]);} };
  const x=setup(t,{env:{EQQ_CHAT:'1'},replies});
  await x.login();
  const direct=record(4,{chatType:1,peerUid:peer,senderUin:7654321});
  const mention=record(5);
  mention.elements.unshift({elementType:1,textElement:{atType:2,atNtUid:self,content:'@小号'}});
  x.initial.deliver(frame(direct,mention,record(6),direct));
  await turn();
  const chats = x.sockets.filter(s=>s.body?.kind==='chat');
  assert.equal(chats.length,2);
  assert.deepEqual(x.messages().map(s=>s.body.event.event_id),['5','6']);
  assert.equal(x.messages()[0].body.event.mention,undefined);
  chats[0].chunk(JSON.stringify({ok:true,status:'reply',event_id:'4',reply:'合成私聊'})+'\n');
  chats[1].chunk(JSON.stringify({ok:true,status:'reply',event_id:'4',reply:'编号不同'})+'\n');
  await turn();
  assert.deepEqual(sent,[['4','合成私聊']]);
  x.initial.deliver(frame(record(7,{chatType:1,peerUid:peer})));
  await turn();
  const pending=x.sockets.at(-1);
  x.plugin.onLogout();
  pending.chunk(JSON.stringify({ok:true,status:'reply',event_id:'7',reply:'过期'})+'\n');
  await turn();
  assert.equal(sent.length,1);
});

test('immediate lifecycle exports, load/login/ready heartbeat, bounded fragmented acknowledgements', async t => {
  const x = setup(t);
  assert.equal(typeof x.plugin.onLogin, 'function');
  assert.equal(typeof x.plugin.onBrowserWindowCreated, 'function');
  assert.equal(x.pulse().ms, 10000);
  x.initial.deliver(frame(record(1)));
  await turn();
  const first = x.sockets[0];
  assert.deepEqual(first.body, { kind: 'state', uid: null, client: 'loaded' });
  first.ack();
  x.pulse().fn();
  await turn();
  assert.deepEqual(x.states()[1].body, { kind: 'state', uid: null, client: 'login' });
  x.states()[1].ack();
  x.plugin.onLogin(self);
  x.pulse().fn();
  x.initial.deliver(frame(record(2)));
  await turn();
  assert.equal(x.states().length, 3);
  assert.deepEqual(x.states()[2].body, { kind: 'state', uid: self, client: 'ready' });
  assert.equal(x.messages().length, 0);
  x.states()[2].chunk('{"ok":true,');
  x.states()[2].chunk('"status":"ready"}\n');
  await turn();
  assert.equal(x.messages().length, 1);
  assert.deepEqual(x.messages()[0].body, {
    kind: 'message',
    event: { account: self, group: '12345678', speaker: peer, event_id: '2', text: '周六在北门集合。', time: now },
  });
  x.messages()[0].ack();
  x.pulse().fn();
  await turn();
  assert.equal(x.states().at(-1).body.client, 'ready');
  for (const s of x.sockets) {
    assert.equal(s.path, '/run/eqqbridge/in.sock');
    assert.deepEqual(s.writes, [JSON.stringify(s.body) + '\n']);
  }
});

test('single and array session events pin just the UID for each accepted window channel', async t => {
  for (const channel of ['RM_IPCFROM_MAIN11', 'RM_IPCFROM_11', 'IPC_DOWN_11']) {
    for (const batch of [true, false]) {
      const x = setup(t);
      const login = session(self);
      let read = false;
      Object.defineProperty(login.payload, 'other', { enumerable: true, get() { read = true; } });
      const packet = batch ? [frame(record(1)), login, frame(record(2))] : login;
      x.initial.webContents.send(channel, {}, packet);
      if (!batch) x.initial.webContents.send(channel, frame(record(2)));
      await turn();
      assert.deepEqual(x.states().at(-1).body, { kind: 'state', uid: self, client: 'ready' });
      x.states().at(-1).ack();
      await turn();
      assert.equal(read, false);
      assert.deepEqual(x.messages().map(s => s.body.event.event_id), ['2']);
      x.app.emit('before-quit');
    }
  }
});

test('only native channels and receives are used, duplicate windows retain original behavior', async t => {
  const x = setup(t), second = windowWithId(12);
  x.app.emit('browser-window-created', {}, second);
  x.plugin.onBrowserWindowCreated(second);
  x.app.emit('ready');
  x.plugin.onBrowserWindowCreated(x.initial);
  const bad = [session('u_FalseLogin'), frame(record(1))];
  x.initial.webContents.send('IPC_DOWN_12', null, bad);
  x.initial.webContents.send('private', null, bad);
  x.initial.deliver({ cmdName: 'fake/onSessionInitComplete', payload: { uid: 'u_FalseLogin' } });
  await x.login();
  const packet = frame(record(5), record(6, { senderUid: self }), record(7, { chatType: 1 }));
  assert.equal(second.deliver(packet), 'original');
  assert.equal(second.calls.length, 1);
  assert.equal(second.calls[0].receiver, second.webContents);
  assert.equal(second.calls[0].args[2], packet);
  x.initial.deliver(packet);
  second.deliver({ ...frame(record(8)), cmdName: 'nodeIKernelMsgListener/onAddSendMsg' });
  await turn();
  assert.deepEqual(x.messages().map(s => s.body.event.event_id), ['5']);
  second.webContents.emit('destroyed');
  assert.equal(second.webContents.send, second.original);
  second.deliver(frame(record(9)));
  await turn();
  assert.equal(x.messages().length, 1);
});

test('a switch cancels old sockets and queued records and never admits a second identity', async t => {
  const x = setup(t);
  await x.login();
  x.initial.deliver(frame(...Array.from({ length: 8 }, (_, i) => record(i + 1))));
  await turn();
  assert.equal(x.messages().length, 3);
  x.initial.deliver([session('u_Different'), frame(record(9))]);
  await turn();
  assert.ok(x.messages().every(s => s.closed));
  assert.deepEqual(x.states().at(-1).body, { kind: 'state', uid: null, client: 'login' });
  x.states().at(-1).ack();
  x.plugin.onLogin('u_Different');
  x.initial.deliver(frame(record(10)));
  for (const s of x.messages()) s.ack();
  await turn();
  assert.equal(x.messages().length, 3);
  assert.ok(x.states().every(s => !s.body.uid || s.body.uid === self));
  x.plugin.onLogin(self);
  await turn();
  x.states().at(-1).ack();
  x.initial.deliver(frame(record(11)));
  await turn();
  assert.equal(x.messages().at(-1).body.event.event_id, '11');
  x.plugin.onLogout();
  assert.ok(x.messages().every(s => s.closed));
});

test('bounded concurrency, burst queue and stale work discard', async t => {
  const x = setup(t);
  await x.login();
  for (let i = 1; i <= 95; i++) x.initial.deliver(frame(record(i)));
  await turn();
  assert.equal(x.messages().length, 3);
  for (let i = 0; i < 70; i++) {
    const active = x.messages().filter(s => !s.closed);
    assert.ok(active.length <= 3);
    if (!active.length) break;
    active[0].ack();
    await turn();
  }
  assert.equal(x.messages().length, 64);
  x.initial.deliver(frame(record(101), record(102), record(103), record(104)));
  await turn();
  x.advance(61);
  x.messages().at(-1).ack();
  await turn();
  assert.equal(x.messages().length, 67);
});

test('socket failures do not log, replay, authorize a bad ack or alter native return values', async t => {
  const x = setup(t);
  await turn();
  const fail = () => x.sockets.at(-1).emit('error', Error('unavailable'));
  fail();
  x.offline(true);
  x.plugin.onLogin(self);
  assert.equal(x.initial.deliver(frame(record(1))), 'original');
  x.offline(false);
  for (const bad of ['not-json\n', '{"ok":true}\n', '{"ok":false,"status":"block"}\n', 'x'.repeat(4097)]) {
    x.pulse().fn();
    await turn();
    x.sockets.at(-1).chunk(bad);
    x.initial.deliver(frame(record(2)));
    await turn();
    assert.equal(x.messages().length, 0);
  }
  x.pulse().fn();
  await turn();
  const request = x.sockets.at(-1);
  for (const timer of x.timeouts) timer.fn();
  assert.ok(request.closed);
  request.ack();
  await turn();
  assert.equal(x.messages().length, 0);
  x.pulse().fn();
  await turn();
  x.sockets.at(-1).ack();
  x.initial.deliver(frame(record(3)));
  await turn();
  fail();
  x.initial.deliver(frame(record(3)));
  await turn();
  assert.equal(x.messages().length, 1);
});

test('quitting detaches observers without disturbing later wrappers and closes active sockets', async t => {
  const x = setup(t), other = windowWithId(13);
  x.plugin.onBrowserWindowCreated(other);
  const prior = other.webContents.send;
  const later = other.webContents.send = function(...args) { return prior.apply(this, args); };
  await x.login();
  x.initial.deliver(frame(record(1)));
  await turn();
  x.app.emit('before-quit');
  assert.equal(x.pulse(), null);
  assert.equal(x.timeouts.size, 0);
  assert.equal(x.initial.webContents.send, x.initial.original);
  assert.equal(other.webContents.send, later);
  assert.ok(x.sockets.every(s => s.closed));
  assert.equal(other.deliver(frame(record(2))), 'original');
  x.plugin.onLogin(self);
  await turn();
  assert.equal(x.messages().length, 1);
});

const enabled = { EQQ_RECEIVE_METRICS: '1' };
const tempPath = '/run/eqqclient/.counters.json.tmp';
const finalPath = '/run/eqqclient/counters.json';

test('metrics default off and require the exact switch', async t => {
  for (const env of [undefined, {}, { EQQ_RECEIVE_METRICS: '0' }, { EQQ_RECEIVE_METRICS: 'true' }]) {
    const x = setup(t, { env });
    await x.login();
    x.initial.deliver(frame(record(1)));
    x.pulse().fn();
    await turn();
    assert.equal(x.storageLoads(), 0);
    assert.equal(x.messages().length, 1);
    x.app.emit('before-quit');
  }
});

test('opt-in snapshots use fixed numeric fields and publish privately on the heartbeat', async t => {
  const calls = [];
  const storage = {
    async writeFile(path, text, opts) { calls.push(['write', path, text, { ...opts }]); },
    async rename(source, dest) { calls.push(['publish', source, dest]); },
    async unlink(path) { calls.push(['cleanup', path]); },
  };
  const x = setup(t, { env: enabled, storage });
  await x.login();
  const wc = x.initial.webContents;
  wc.send('RM_IPCFROM_MAIN11', {}, frame(record(1), record(2, { isBot: true })));
  wc.send('RM_IPCFROM_11', {}, { cmdName: 'private-untrusted-value', payload: {} });
  wc.send('wrong', {}, frame(record(3)));
  x.initial.deliver(frame(record(1), record(4, { selfUid: '' }), record(5)));
  x.initial.deliver({ cmdName: 'onRecvActiveMsg', payload: { msgRecords: [record(6)] } });
  await turn();
  assert.equal(x.messages().length, 2);
  x.messages()[0].chunk('{"ok":true,"status":"untrusted-ack"}\n');
  x.messages()[1].ack(false);
  assert.deepEqual(calls, []);
  assert.equal(x.pulse().ms, 10000);
  x.pulse().fn();
  await turn();
  assert.equal(calls.length, 2);
  const [name, path, raw, options] = calls[0];
  assert.deepEqual([name, path, options], ['write', tempPath, { mode: 0o600, flag: 'wx' }]);
  assert.deepEqual(calls[1], ['publish', tempPath, finalPath]);
  const snapshot = JSON.parse(raw);
  for (const [key, value] of Object.entries(snapshot)) {
    assert.match(key, /^[a-z_]+$/);
    assert.ok(Number.isSafeInteger(value) && value >= 0);
  }
  for (const value of [self, peer, '12345678', '周六', 'untrusted-ack', 'private-untrusted-value', 'RM_IPCFROM_MAIN11'])
    assert.ok(!raw.includes(value));
  const expected = {
    windows_attached: 1, ready_acks: 1, ipc_ready: 4, ipc_rm_main: 1, ipc_rm: 1, ipc_down: 2,
    recv_msg: 2, recv_active: 1, recv_other_cmd: 1, recv_missing_list: 1, recv_batch: 2,
    records: 5, reject_flags: 1, reject_self_uid: 1, projected: 3, duplicate: 1, queued: 2,
    submitted: 2, ack_ok: 1, ack_failed: 1,
  };
  for (const [key, val] of Object.entries(expected)) assert.equal(snapshot[key], val, key);
  x.states().at(-1).ack();
  x.initial.deliver({ cmdName: '__proto__' });
  x.pulse().fn();
  await turn();
  assert.deepEqual(Object.keys(JSON.parse(calls[2][2])), Object.keys(snapshot));
  assert.equal(JSON.parse(calls[2][2]).recv_other_cmd, 2);
});

test('slow or failed metric storage never blocks delivery, overlaps, or removes the last snapshot', async t => {
  const calls = [];
  let complete;
  const storage = {
    async writeFile() {
      calls.push('write');
      if (!complete) await new Promise(resolve => { complete = resolve; });
    },
    async rename() { calls.push('rename'); throw new Error('no disk'); },
    async unlink(path) { calls.push(path); throw new Error('read only'); },
  };
  const x = setup(t, { env: enabled, storage });
  await x.login();
  x.pulse().fn();
  x.pulse().fn();
  x.initial.deliver(frame(record(1)));
  await turn();
  assert.deepEqual(calls, ['write']);
  assert.equal(x.messages().length, 1);
  x.messages()[0].ack();
  complete();
  await turn();
  assert.deepEqual(calls, ['write', 'rename', tempPath]);
  x.pulse().fn();
  x.initial.deliver(frame(record(2)));
  await turn();
  assert.deepEqual(calls, ['write', 'rename', tempPath, 'write', 'rename', tempPath]);
  assert.equal(x.messages().length, 2);
});
