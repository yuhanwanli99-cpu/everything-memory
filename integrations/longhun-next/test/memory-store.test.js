import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { createConnectionStore } from '../src/account-config.js';
import { createMemoryStore } from '../src/memory-store.js';
import { DEFAULT_MEMORY_POLICY, planMemoryContext, validateMemoryPolicy } from '../src/memory-policy.js';

const A = 'u_BotA_123456', B = 'u_BotB_123457', U = 'u_Player_23456', V = 'u_Other_45678';
const g1 = '9900009901', g2 = '1234567890';

function fixture(t) {
  const base = fs.realpathSync(os.tmpdir()), root = fs.mkdtempSync(path.join(base, 'next-memory-'));
  const profiles = createConnectionStore({ dataRoot: root });
  profiles.saveAccess(A, { allowGroups: [g1, g2], denyGroups: [] });
  profiles.saveAccess(B, { allowGroups: [g1, g2], denyGroups: [] });
  const memory = createMemoryStore({ location: profiles.memoryLocation, getAccess: profiles.readAccess });
  const auto = createMemoryStore({ location:profiles.autoMemoryLocation, getAccess:profiles.readAccess, automatic:true });
  t.after(() => {
    auto.close(); memory.close();
    if (path.dirname(root) !== base || !path.basename(root).startsWith('next-memory-') || fs.realpathSync(root) !== root) throw Error('unsafe cleanup');
    fs.rmSync(root, { recursive: true, force: true });
  });
  return { profiles, memory, auto };
}

test('legacy budget, trigger and target apply to whole episodes, with weighted excerpts and no source deletions', () => {
  assert.equal(DEFAULT_MEMORY_POLICY.budgetTokens, 600000);
  assert.throws(() => validateMemoryPolicy({ ...DEFAULT_MEMORY_POLICY, extra: true }), { code: 'MEMORY_POLICY_INVALID' });
  const policy = validateMemoryPolicy({ ...DEFAULT_MEMORY_POLICY, enabled: true, budgetTokens: 15000, modelLimitTokens: 12000 });
  const episodes = Array.from({ length: 30 }, (_, i) => ({ seq: i + 1, u: (i === 0 ? '更正：确认颜色是蓝色。' : '普通消息：' + i) + '文'.repeat(120), a: '回'.repeat(55) }));
  const plan = planMemoryContext({ policy, baselineBytes: 400, episodes, facts: [] });
  assert.equal(plan.report.budget, 12000);
  assert.equal(plan.report.compacted, true);
  assert.equal(plan.report.targetMet, true);
  assert.ok(plan.report.estimate <= 3600);
  assert.ok(plan.reset.covered < 30);
  assert.ok(plan.reset.items.some(x => x.kind === 'correction'));
  assert.equal(episodes.length, 30);
  assert.ok(JSON.parse(plan.context).recent.every(pair => pair.user && pair.assistant));
  const noRoomForSummary = planMemoryContext({ policy, baselineBytes: 2700, episodes });
  assert.equal(noRoomForSummary.report.targetMet, false);
  assert.equal(noRoomForSummary.reset, null);
  assert.throws(() => planMemoryContext({ policy, baselineBytes: 12000, episodes }), { code: 'MEMORY_CONTEXT_LIMIT' });
});

test('candidate review, two-way group sharing and forget operations cannot bridge account/actor boundaries', t => {
  const { memory, profiles } = fixture(t);
  assert.deepEqual(memory.view(A), { scopes: [], selected: null });
  assert.equal(fs.existsSync(profiles.memoryLocation(A)), false);
  const scope = memory.scopeOf(A, g1, U), otherGroup = memory.scopeOf(A, g2, U);
  const otherUser = memory.scopeOf(A, g1, V), otherRobot = memory.scopeOf(B, g1, U);
  const proposal = { lane: 'fact', op: 'upsert', label: '喜欢的饮料', value: '喜欢喝茉莉茶' };
  assert.deepEqual(memory.commit(scope, { eventId: '123', proposal }), { archived: false, pending: true });
  assert.equal(memory.query(scope, 'fact').length, 0);
  assert.throws(() => memory.view(B, scope.id), { code: 'MEMORY_SCOPE_DENIED' });
  const row = memory.view(A, scope.id).selected.pending[0];
  assert.deepEqual({ key: row.key, value: row.value }, { key: '喜欢的饮料', value: '喜欢喝茉莉茶' });
  memory.review(A, scope.id, row.id, 'approve');
  assert.throws(() => memory.review(A, scope.id, row.id, 'approve'), { code: 'MEMORY_CANDIDATE_GONE' });
  assert.equal(memory.query(scope, 'fact', '你还记得我喜欢喝什么吗')[0].value, '喜欢喝茉莉茶');
  for (const s of [otherGroup, otherUser, otherRobot]) assert.deepEqual(memory.query(s, 'fact'), []);
  assert.throws(() => memory.setSharing(A, scope.id, [g1]), { code: 'MEMORY_SHARING_INVALID' });
  memory.setSharing(A, scope.id, [g1, g2]);
  assert.deepEqual(memory.query(otherGroup, 'fact').map(x => x.shared), [true]);
  assert.deepEqual(memory.query(otherUser, 'fact'), []);
  assert.deepEqual(memory.query(otherRobot, 'fact'), []);
  memory.commit(scope, { eventId: '124', proposal: { lane: 'slang', op: 'upsert', label: '星灯', value: '同伴项目的外号' } });
  memory.review(A, scope.id, memory.view(A, scope.id).selected.pending[0].id, 'approve');
  assert.equal(memory.query(scope, 'slang', '星灯')[0].value, '同伴项目的外号');
  assert.deepEqual(memory.query(otherGroup, 'slang'), []);
  profiles.saveAccess(A, { allowGroups: [g1, g2], denyGroups: [g1] });
  memory.invalidateSharingContext(A);
  assert.deepEqual(memory.query(otherGroup, 'fact'), []);
  assert.throws(() => memory.query(scope, 'fact'), { code: 'MEMORY_SCOPE_DENIED' });
  memory.erase(A, scope.id);
  assert.deepEqual(memory.view(A, scope.id).selected.facts, []);
});

test('archive survives SQLite reload, compacts only derived context and scrubs credentials', t => {
  const { memory } = fixture(t), s = memory.scopeOf(A, g1, U);
  for (let i = 1; i <= 18; i++) memory.commit(s, { eventId: String(i),
    reply: { u: '会话 ' + i + ' 密钥:sk-not-real-09 ' + '字'.repeat(160), a: '答复 ' + '文'.repeat(42) } });
  assert.equal(memory.view(A, s.id).selected.episodeCount, 18);
  memory.commit(s, { eventId: '1', reply: { u: '重复', a: '不会覆盖' } });
  const prior = memory.context(s, DEFAULT_MEMORY_POLICY, 600, '会话');
  assert.doesNotMatch(prior.context, /not-real|不会覆盖/);
  memory.close();
  const compact = memory.context(s, { ...DEFAULT_MEMORY_POLICY, budgetTokens: 14500, modelLimitTokens: 12500 }, 600, '会话');
  assert.equal(compact.report.compacted, true);
  assert.equal(compact.report.targetMet, true);
  const view = memory.view(A, s.id).selected;
  assert.equal(view.episodeCount, 18);
  assert.ok(view.summaryEntries > 0);
  assert.throws(() => memory.commit(s, { eventId: '19', proposal: { lane: 'fact', op: 'upsert', label: 'Key', value: '密码:unsafe' } }),
    { code: 'MEMORY_CANDIDATE_INVALID' });
  assert.throws(() => memory.query({ ...s, senderUid: V }, 'fact'), { code: 'MEMORY_SCOPE_DENIED' });
});

test('confirmed turn projection isolates account, group and speaker, rejects forged scopes and never reveals prior manual content', t=>{
  const {memory,auto,profiles}=fixture(t);
  const s=auto.scopeOf(A,g1,U), other=auto.scopeOf(A,g2,U), manual=memory.scopeOf(A,g1,U);
  for(const [scope,question] of [[s,'一号群'],[other,'二号群']]) {
    auto.commit(scope,{eventId:'12345',reply:{u:question,a:'确认'+question}});
    auto.commit(scope,{eventId:'12345',reply:{u:'重复',a:'不应出现'}});
  }
  assert.equal(auto.confirmed(s,'activity').confirmedTurns,1);
  assert.deepEqual(auto.confirmed(s,'recent').turns,[{question:'一号群',reply:'确认一号群'}]);
  assert.deepEqual(auto.confirmed(auto.scopeOf(B,g1,U),'own').turns,[]);
  assert.deepEqual(auto.confirmed(auto.scopeOf(A,g1,V),'own').turns,[]);
  assert.throws(()=>auto.confirmed(manual,'recent'),{code:'MEMORY_SCOPE_DENIED'});
  assert.throws(()=>memory.confirmed(manual,'recent'),{code:'MEMORY_SCOPE_DENIED'});
  assert.throws(()=>auto.confirmed({...s,groupId:g2},'own'),{code:'MEMORY_SCOPE_DENIED'});
  assert.throws(()=>auto.confirmed(s,'recent',9),{code:'MEMORY_SCOPE_DENIED'});
  auto.erase(A,s.id); assert.deepEqual(auto.confirmed(s,'own').turns,[]);
  assert.deepEqual(auto.confirmed(other,'own').turns,[{reply:'确认二号群'}]);
  profiles.saveAccess(A,{allowGroups:[g1,g2],denyGroups:[g2]});
  assert.throws(()=>auto.confirmed(other,'recent'),{code:'MEMORY_SCOPE_DENIED'});
});

const pin = (id, version = 1) => ({ id, version, digest: (version === 1 ? 'a' : 'b').repeat(64) });

test('Everything references extend v1 lazily, replace in place, and never cross login, archive, group or speaker', t => {
  const { memory, auto, profiles } = fixture(t);
  const own = memory.scopeOf(A, g1, U), shared = memory.scopeOf(A, g2, U), same = auto.scopeOf(A, g1, U);
  const reply = { u: '当前问题', a: '答复' };
  for (const scope of [own, shared]) memory.commit(scope, { eventId: '1', reply });
  auto.commit(same, { eventId: '1', reply });
  memory.setSharing(A, own.id, [g1, g2]);
  memory.close();
  assert.deepEqual(memory.adminBinding(A, own.id), own);
  assert.deepEqual(memory.view(A, own.id).selected.pins, []);
  assert.deepEqual(memory.pins(own), []);
  memory.unpin(A, own.id, 1);
  const db = new DatabaseSync(profiles.memoryLocation(A), { readOnly: true });
  try {
    assert.equal(db.prepare('PRAGMA user_version').get().user_version, 1);
    assert.equal(db.prepare("SELECT name FROM sqlite_schema WHERE name='everything_pins'").get(), undefined);
  } finally { db.close(); }
  for (const id of [1, 2, 3]) memory.pin(A, own.id, pin(id));
  assert.throws(() => memory.pin(A, own.id, pin(4)), { code: 'MEMORY_CAPACITY' });
  memory.pin(A, own.id, pin(2, 2));
  memory.close();
  const expected = [pin(1), pin(2, 2), pin(3)];
  assert.deepEqual(memory.pins(own), expected);
  assert.deepEqual(memory.view(A, own.id).selected.pins, expected);
  assert.deepEqual(memory.pins(shared), []);
  assert.deepEqual(memory.pins(memory.scopeOf(A, g1, V)), []);
  assert.deepEqual(memory.pins(memory.scopeOf(B, g1, U)), []);
  assert.deepEqual(auto.pins(same), []);
  assert.throws(() => auto.pins(own), { code: 'MEMORY_SCOPE_DENIED' });
  assert.throws(() => memory.pins({ ...own, senderUid: V }), { code: 'MEMORY_SCOPE_DENIED' });
  assert.throws(() => memory.pin(B, own.id, pin(1)), { code: 'MEMORY_SCOPE_DENIED' });
  assert.throws(() => memory.unpin(B, own.id, 1), { code: 'MEMORY_SCOPE_DENIED' });
  memory.pin(A, shared.id, pin(1, 2));
  auto.pin(A, same.id, pin(1));
  memory.erase(A, own.id);
  assert.deepEqual(memory.pins(own), []);
  assert.deepEqual(memory.pins(shared), [pin(1, 2)]);
  assert.deepEqual(auto.pins(same), [pin(1)]);
  auto.erase(A, same.id);
  assert.deepEqual(auto.pins(same), []);
  assert.throws(() => auto.adminBinding(A, same.id), { code: 'MEMORY_SCOPE_DENIED' });
});

test('Everything pins reject bad references, recheck group access on every use and permit local removal after revocation', t => {
  const { auto, profiles } = fixture(t), s = auto.scopeOf(A, g1, U);
  assert.throws(() => auto.pin(A, s.id, pin(1)), { code: 'MEMORY_SCOPE_DENIED' });
  auto.commit(s, { eventId: '3', reply: { u: '问题', a: '回答' } });
  for (const bad of [null, pin(0), pin('1'), pin(-5), pin(1.2), pin(Number.MAX_SAFE_INTEGER + 1),
    pin(1, 0), pin(1, 1.2), { ...pin(1), digest: 'A'.repeat(64) }, { ...pin(1), digest: 'b'.repeat(63) },
    { ...pin(1), text: '正文不能持久化' }, { ...pin(1), get id() { throw Error('unexpected access'); } }]) {
    assert.throws(() => auto.pin(A, s.id, bad), { code: 'MEMORY_CANDIDATE_INVALID' });
  }
  auto.pin(A, s.id, pin(1));
  assert.throws(() => auto.unpin(A, s.id, '1'), { code: 'MEMORY_CANDIDATE_INVALID' });
  profiles.saveAccess(A, { allowGroups: [g1, g2], denyGroups: [g1] });
  for (const action of [() => auto.pins(s), () => auto.adminBinding(A, s.id), () => auto.pin(A, s.id, pin(2))]) {
    assert.throws(action, { code: 'MEMORY_SCOPE_DENIED' });
  }
  assert.deepEqual(auto.view(A, s.id).selected.pins, [pin(1)]);
  auto.unpin(A, s.id, 1);
  assert.deepEqual(auto.view(A, s.id).selected.pins, []);
  profiles.saveAccess(A, { allowGroups: [g1, g2], denyGroups: [] });
  assert.deepEqual(auto.pins(s), []);
  assert.equal(auto.confirmed(s, 'activity').confirmedTurns, 1);
});

test('an incompatible Everything table cannot provide references or receive writes', t => {
  const { memory, profiles } = fixture(t), s = memory.scopeOf(A, g1, U);
  memory.commit(s, { eventId: '1', reply: { u: '问题', a: '回答' } });
  memory.close();
  const db = new DatabaseSync(profiles.memoryLocation(A));
  try { db.exec('CREATE TABLE everything_pins (other TEXT)'); } finally { db.close(); }
  assert.throws(() => memory.pins(s), { code: 'MEMORY_STORAGE_UNSAFE' });
  assert.throws(() => memory.pin(A, s.id, pin(1)), { code: 'MEMORY_STORAGE_UNSAFE' });
  assert.match(memory.context(s, DEFAULT_MEMORY_POLICY, 100, '').context, /问题/);
});

test('one-turn external facts share the existing budget without changing the archive, compaction watermark or local facts', t => {
  const { memory, profiles } = fixture(t), s = memory.scopeOf(A, g1, U);
  for (let i = 1; i <= 14; i++) memory.commit(s, {
    eventId: String(i), reply: { u: '问题' + i + '文'.repeat(170), a: '答'.repeat(65) }
  });
  memory.pin(A, s.id, pin(1));
  memory.close();
  const before = fs.readFileSync(profiles.memoryLocation(A));
  const policy = { ...DEFAULT_MEMORY_POLICY, budgetTokens: 14000, modelLimitTokens: 14000 };
  const fact = { key: 'Everything 群资料', value: '春游日期在下周六', shared: true };
  const result = memory.context(s, policy, 200, '春游', [fact]);
  assert.equal(result.report.compacted, true);
  assert.ok(result.report.estimate <= result.report.budget);
  assert.deepEqual(JSON.parse(result.context).facts, [fact]);
  const little = memory.context(s, policy, 3900, '春游', [fact]);
  assert.equal(little.report.retainedFacts, 0);
  assert.doesNotMatch(little.context, /春游日期/);
  for (const invalid of [null, [fact, fact, fact, fact], [{ ...fact, shared: false }], [{ ...fact, source: 'other' }],
    [{ ...fact, value: 'a'.repeat(601) }], [{ ...fact, value: '密码:unsafe' }]]) {
    assert.throws(() => memory.context(s, policy, 200, '春游', invalid), { code: 'MEMORY_CANDIDATE_INVALID' });
  }
  assert.deepEqual(memory.query(s, 'fact'), []);
  assert.equal(memory.view(A, s.id).selected.summaryEntries, 0);
  memory.close();
  assert.deepEqual(fs.readFileSync(profiles.memoryLocation(A)), before);
  assert.doesNotMatch(memory.context(s, DEFAULT_MEMORY_POLICY, 200, '春游').context, /春游日期/);
});

test('new local facts retain relevant history while corrections, removal and shared overrides retire previous context', t => {
  const { memory, auto } = fixture(t);
  const approve = (store, scope, value) => {
    const proposal = { lane: 'fact', op: value ? 'upsert' : 'remove', label: '饮料', value };
    store.commit(scope, { eventId: '10', proposal });
    store.review(A, scope.id, store.view(A, scope.id).selected.pending[0].id, 'approve');
  };
  const s = auto.scopeOf(A, g1, U), reply = { u: '刚才的问题', a: '之前的回答' };
  auto.commit(s, { eventId: '1', reply });
  approve(auto, s, '绿茶');
  assert.equal(auto.confirmed(s, 'activity').confirmedTurns, 1);
  approve(auto, s, '红茶');
  assert.equal(auto.confirmed(s, 'activity').confirmedTurns, 0);
  assert.equal(auto.view(A, s.id).selected.episodeCount, 1);
  auto.commit(s, { eventId: '2', reply });
  approve(auto, s, null);
  assert.equal(auto.confirmed(s, 'activity').confirmedTurns, 0);
  const first = memory.scopeOf(A, g1, U), second = memory.scopeOf(A, g2, U);
  approve(memory, first, '绿茶');
  memory.setSharing(A, first.id, [g1, g2]);
  memory.commit(second, { eventId: '1', reply });
  assert.equal(memory.query(second, 'fact')[0].shared, true);
  approve(memory, second, '咖啡');
  assert.doesNotMatch(memory.context(second, DEFAULT_MEMORY_POLICY, 200, '饮料').context, /之前的回答|绿茶/);
});
