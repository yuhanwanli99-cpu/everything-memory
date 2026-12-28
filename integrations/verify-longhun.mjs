// Launched by tests/test_longhun_exchange.py. Never contacts the regular Personal.cmd tunnel.
import assert from 'node:assert/strict';
import http from 'node:http';
import { EventEmitter } from 'node:events';
import { createConnectionStore } from './longhun-next/src/account-config.js';
import { createMemoryStore } from './longhun-next/src/memory-store.js';
import { DEFAULT_MEMORY_POLICY } from './longhun-next/src/memory-policy.js';
import { createEverythingBridge } from './longhun-next/src/everything-memory.js';
import { createSettingsHost, isQQSettingsFrame } from './longhun-next/src/settings-host.js';

const [portString, dataRoot, marker] = process.argv.slice(2);
const port = Number(portString);
assert.ok(Number.isInteger(port) && port > 1024 && port <= 65535 && ![18428,18429].includes(port));
assert.match(marker, /^[a-f0-9]{32}$/);
const url = 'http://127.0.0.1:' + port + '/api/';
async function web(route, payload, method = 'POST') {
  const res = await fetch(url + route, {
    method: payload ? method : 'GET', redirect: 'error', signal: AbortSignal.timeout(5000),
    headers: { 'Content-Type': 'application/json' }, body: payload && JSON.stringify(payload)
  });
  assert.equal(res.status, 200);
  return res.json();
}
assert.equal((await web('memories/1')).record.text, marker);
let network = 0;
const request = (options, cb) => {
  network++;
  assert.equal(options.hostname, '127.0.0.1');
  assert.equal(options.port, 18428);
  return http.request({ ...options, port }, cb);
};
const uid = 'u_FixtureOwner', actor = 'u_FixturePlayer', group = '100001';
const connections = createConnectionStore({ dataRoot });
connections.saveAccess(uid, { allowGroups: [group, '100002'], denyGroups: [] });
connections.saveMemoryPolicy(uid, { ...DEFAULT_MEMORY_POLICY, enabled: true });
const local = createMemoryStore({ location: connections.memoryLocation, getAccess: connections.readAccess });
const recall = createEverythingBridge({ request });
const approvals = [];
const host = createSettingsHost({
  connections, everythingRequest: request, allowFrame: event => isQQSettingsFrame(event, '/fake/qq'),
  async confirmEverything(sender, message, detail) { approvals.push({ message, detail }); return true; },
  fetchImpl() { throw Error('No model should be called'); }
});
const sender = new EventEmitter();
sender.mainFrame = { url: 'app://./renderer/index.html#/setting' };
sender.send = () => {};
const event = { sender, senderFrame: sender.mainFrame };
const binding = local.scopeOf(uid, group, actor);
const retrieve = (scope = binding) => recall.recall(local, scope, '观星活动在哪里集合',
  () => true, new AbortController().signal);
try {
  host.login(uid);
  const { ticket } = await host.invoke('status', event);
  assert.ok(ticket);
  const call = (op, more, e = event) => host.invoke('everythingMemory', e,
    { ticket, confirm: true, scopeId: binding.id, action: op, ...more });
  const proposal = { op: 'upsert', lane: 'fact', label: '天文社安排', value: '周日开放天文台' };
  local.commit(binding, { eventId: '108', proposal });
  const fact = { key: proposal.label, value: proposal.value };
  assert.equal((await call('export', fact)).code, 'EVERYTHING_CHANGED');
  assert.equal((await call('pin', { id: 1, url: 'invalid' })).ok, false);
  assert.equal((await call('pin', { id: 1, archive: 'auto' })).ok, false);
  assert.equal((await call('pin', { id: 1 }, { ...event, senderFrame: { url: 'https://invalid.invalid' } })).ok, false);
  assert.equal(network, 0);
  const candidate = local.view(uid, binding.id).selected.pending[0];
  local.review(uid, binding.id, candidate.id, 'approve');
  const saved = await call('export', fact);
  assert.equal(saved.ok, true, JSON.stringify(saved));
  assert.deepEqual(await call('export', fact), saved);
  const hits = await web('memories?q=' + encodeURIComponent('天文台'));
  assert.equal(hits.items.length, 1);
  assert.equal(hits.items[0].actor, 'other');
  assert.equal(hits.items[0].id, saved.id);
  assert.equal((await call('pin', { id: saved.id })).code, 'EVERYTHING_INELIGIBLE');
  assert.equal((await call('pin', { id: 1 })).code, 'EVERYTHING_INELIGIBLE');
  const r = await web('memories', { text: '观星活动在月台集合', source: '龙魂共享', kind: 'note', actor: 'owner' });
  const ref = { id: r.id };
  assert.deepEqual(await call('pin', ref), { ok: true, id: r.id, version: 1 });
  assert.equal((await retrieve())[0].value, r.text);
  const prior = network;
  assert.deepEqual(await retrieve(local.scopeOf(uid, group, 'u_OtherActor')), []);
  assert.deepEqual(await retrieve(local.scopeOf(uid, '100002', actor)), []);
  assert.equal(network, prior);
  const updated = await web('memories/' + r.id, { text: '观星活动改在东门集合', expected_version: 1 }, 'PATCH');
  assert.deepEqual(await retrieve(), []);
  assert.equal((await call('pin', ref)).version, 2);
  assert.deepEqual(await retrieve(), [{ key: 'Everything 群资料', value: updated.text, shared: true }]);
  assert.ok(!approvals.at(-1).detail.includes(r.text));
  assert.equal((await call('unpin', ref)).ok, true);
  assert.deepEqual(await retrieve(), []);
  assert.equal((await call('pin', ref)).version, 2);
  await web('memories/' + r.id + '/forget', { confirm: true, expected_ids: [r.id], expected_versions: [updated.version] });
  assert.deepEqual(await retrieve(), []);
  assert.equal(JSON.stringify(approvals).includes(marker), false);
  assert.equal(JSON.stringify(local.view(uid, binding.id)).includes(updated.text), false);
  console.log(JSON.stringify({ saved: saved.id, reviewed: approvals.length, revised: updated.version }));
} finally {
  host.close();
  local.close();
}
