import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { Readable } from 'node:stream';
import { createEverythingBridge } from '../src/everything-memory.js';

const status = { app: 'everything-memory', demo: false, deployment: { kind: 'vps' } };
const note = { id: 5, version: 2, is_current: true, actor: 'owner', kind: 'note',
  source: '龙魂共享', text: '观星活动周五集合', history: [{ text: '私有历史' }] };
const fact = { lane: 'fact', key: '社团活动', value: '周末天文观测' };
const binding = { uid: 'u_OnlyFixture', groupId: '100005', senderUid: 'u_OtherFixture', id: 'e'.repeat(64) };
const pin = { action: 'pin', scopeId: binding.id, id: 5 };
const save = { action: 'export', scopeId: binding.id, key: fact.key, value: fact.value };

function harness() {
  const s = { status, record: { ...note }, facts: [fact], pins: [], calls: [], approvals: [], live: true,
    allowed: true, online: true, reply: {}, review: {}, signal: new AbortController().signal };
  const store = {
    adminBinding: () => binding, view: () => ({ selected: { facts: s.facts, pins: s.pins } }),
    pin(uid, scope, ref) { assert.equal(scope, binding.id); s.pins = [ref]; },
    unpin() { s.pins = []; }, pins: () => s.pins
  };
  const bridge = createEverythingBridge({
    async confirm(_, message, detail) {
      s.approvals.push([message, detail]);
      s.duringDialog?.();
      return s.allowed;
    },
    request(options, consume) {
      const { hostname, port, path, method, agent } = options;
      const req = new EventEmitter();
      req.end = data => {
        const payload = data && JSON.parse(data);
        s.calls.push({ hostname, port, path, method, agent, payload });
        if (!s.online || options.signal.aborted) return req.emit('error', Error('sensitive details'));
        const response = payload ? { id: 20, version: 1, is_current: true, ...payload, ...s.reply } :
          path === '/api/status' ? s.status : { record: s.record, contradicts: [], uncertain: [], ...s.review };
        const input = Readable.from([Buffer.from(JSON.stringify(response))]);
        input.statusCode = (payload ? s.writeStatus : s.statusCode) ?? 200;
        input.headers = { 'content-type': 'application/json', 'x-everything-replica': 'pending', ...s.headers };
        input.complete = true;
        consume(input);
      };
      return req;
    }
  });
  s.act = p => bridge.manage({ store, uid: binding.uid, p, check() {
    if (!s.live) throw Object.assign(Error(), { code: 'CONNECTION_SESSION_CHANGED' });
  } });
  s.recall = (q = '观星活动几点集合') => bridge.recall(store, binding, q, () => s.live, s.signal);
  return s;
}

test('Everything resolves exact opt-in owner notes, projects only current text, never submits the question', async () => {
  const s = harness();
  assert.deepEqual(await s.recall(), []);
  assert.equal(s.calls.length, 0);
  assert.deepEqual(await s.act(pin), { ok: true, id: 5, version: 2 });
  assert.deepEqual(Object.keys(s.pins[0]).sort(), ['digest', 'id', 'version']);
  assert.doesNotMatch(JSON.stringify(s.approvals), /私有历史/);
  assert.deepEqual(await s.recall(), [{ key: 'Everything 群资料', value: note.text, shared: true }]);
  assert.deepEqual(await s.recall('下周火锅店订位'), []);
  assert.ok(s.calls.every(r => r.hostname === '127.0.0.1' && r.port === 18428 && !r.agent &&
    ['/api/status', '/api/memories/5?projection=longhun'].includes(r.path) && r.method === 'GET' && !r.payload));
  for (const bad of [{ version: 3 }, { text: '观星活动被更换' }, { is_current: false },
    { actor: 'other' }, { kind: 'fact' }, { source: '手动记录' }, { id: 8 }]) {
    s.record = { ...note, ...bad };
    assert.deepEqual(await s.recall(), []);
  }
  s.record = note;
  for (const key of ['contradicts', 'uncertain']) {
    s.review = { [key]: [{ text: '撤回' }] };
    assert.deepEqual(await s.recall(), []);
  }
  s.review = {};
  s.online = false;
  assert.deepEqual(await s.recall(), []);
  const before = s.calls.length;
  await s.act({ ...pin, action: 'unpin' });
  assert.deepEqual(await s.recall(), []);
  assert.equal(s.calls.length, before);
});

test('Everything rejects private, oversize or sensitive notes before preview, detects concurrent edits', async () => {
  for (const bad of [{ actor: 'agent' }, { kind: 'outcome' }, { source: '对话摘要' },
    { text: '观'.repeat(601) }, { text: '隐形ｔｏｋｅｎ＝只有测试' },
    { text: 'EVQ1-模拟片段' }, { text: '验\u200b证码是123456' }, { text: 'x\u202ey' }]) {
    const s = harness(); Object.assign(s.record, bad);
    await assert.rejects(s.act(pin), { code: 'EVERYTHING_INELIGIBLE' });
    assert.equal(s.approvals.length, 0);
  }
  const s = harness();
  s.duringDialog = () => { s.record.version++; };
  await assert.rejects(s.act(pin), { code: 'EVERYTHING_CHANGED' });
  assert.equal(s.pins.length, 0);
  s.allowed = false;
  await assert.rejects(s.act(pin), { code: 'EVERYTHING_CANCELLED' });
  assert.equal(s.pins.length, 0);
});

test('Everything never follows redirects or sends to a demo, recovery drill, expired lease or malformed endpoint', async () => {
  const promoted = harness();
  promoted.status = { ...status, deployment: { kind: 'vps', role: 'recovered', ha: { role: 'promoted' } } };
  assert.equal((await promoted.act(pin)).ok, true);
  for (const failure of [{ status: { ...status, demo: true } }, { status: { ...status, app: 'other' } },
    { status: { ...status, deployment: { kind: 'vps', role: 'recovered' } } },
    { status: { ...status, deployment: { kind: 'vps', ha: { lease_valid: false } } } },
    { statusCode: 302, headers: { location: 'https://example.invalid' } }, { online: false },
    { headers: { 'content-type': 'text/html' } }, { headers: { 'content-length': 200000 } },
    { status: { ...status, large: 'a'.repeat(150000) } }]) {
    const s = Object.assign(harness(), failure);
    await assert.rejects(s.act(save), { code: 'EVERYTHING_UNAVAILABLE' });
    assert.deepEqual(s.calls.map(c => c.path), ['/api/status']);
  }
});

test('Everything export requires an existing approved fact, explicit approval and a stable login and value', async () => {
  const s = harness();
  for (const facts of [[], [{ ...fact, lane: 'slang' }], [{ ...fact, value: '不同' }]]) {
    s.facts = facts;
    await assert.rejects(s.act(save), { code: 'EVERYTHING_CHANGED' });
  }
  assert.equal(s.approvals.length, 0);
  s.facts = [fact]; s.allowed = false;
  await assert.rejects(s.act(save), { code: 'EVERYTHING_CANCELLED' });
  s.allowed = true;
  s.duringDialog = () => { s.live = false; };
  await assert.rejects(s.act(save), { code: 'CONNECTION_SESSION_CHANGED' });
  assert.equal(s.calls.length, 0);
  s.live = true;
  s.duringDialog = () => { s.facts = []; };
  await assert.rejects(s.act(save), { code: 'EVERYTHING_CHANGED' });
  assert.equal(s.calls.some(r => r.method === 'POST'), false);
});

test('Everything export is other/notes only with stable scoped id, replica feedback and no automatic retry', async () => {
  const s = harness();
  assert.deepEqual(await s.act(save), { ok: true, id: 20, version: 1, replica: 'pending' });
  const first = s.calls.at(-1).payload;
  assert.equal(first.actor, 'other'); assert.equal(first.kind, 'note');
  assert.match(first.external_id, /^longhun:fact:[a-f0-9]{64}$/);
  assert.doesNotMatch(JSON.stringify(first), /Fixture|100005|eeeeeeeeeeee/);
  await s.act(save);
  assert.deepEqual(s.calls.at(-1).payload, first);
  s.reply = { text: '网页已更正', version: 2 };
  await assert.rejects(s.act(save), { code: 'EVERYTHING_CHANGED' });
  s.writeStatus = 503;
  await assert.rejects(s.act(save), { code: 'EVERYTHING_UNKNOWN' });
  assert.equal(s.calls.filter(r => r.method === 'POST').length, 4);
});
