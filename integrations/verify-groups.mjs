// Launched by check_longhun.py. Real intake and recall, synthetic native frames, no QQ connection.
import assert from 'node:assert/strict';
import { request } from 'node:http';
import { setTimeout as delay } from 'node:timers/promises';
import { createEverythingBridge } from './longhun-next/src/everything-memory.js';
import { createGroupSummary } from './longhun-next/src/group-summary.js';

const [portString, marker] = process.argv.slice(2);
const port = Number(portString);
assert.ok(Number.isInteger(port) && port > 1024 && port <= 65535 && ![18428, 18429].includes(port));
assert.match(marker, /^[a-f0-9]{32}$/);
async function web(route, body) {
  const response = await fetch('http://127.0.0.1:' + port + '/api/' + route, {
    method: body ? 'POST' : 'GET', redirect: 'error', signal: AbortSignal.timeout(5000),
    headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body)
  });
  assert.equal(response.status, 200, route);
  return response.json();
}
assert.equal((await web('memories/1')).record.text, marker);

let requests = 0;
const bridge = createEverythingBridge({
  request(options, callback) {
    assert.equal(options.hostname, '127.0.0.1');
    assert.equal(options.port, 18428);
    assert.equal(options.agent, false);
    assert.ok(['/api/status', '/api/longhun/ingest', '/api/longhun/recall'].includes(options.path));
    requests++;
    return request({ ...options, port }, callback);
  }
});
const uid = 'u_FixtureOwner', groupId = '100001', a = 'u_FixtureA', b = 'u_FixtureB';
const route = {};
const session = () => createGroupSummary({
  uid, groupId, mode: 'also', bridge, authorize: current => current === route, notify() {}
});
const question = '观星社在哪里集合？';
const north = '观星社周六在北门集合。', west = '观星社周六在西门集合。';
function frame(msgId, senderUid, text, mention = false) {
  const elements = [{ elementType: 1, textElement: { content: text } }];
  if (mention) elements.unshift({ elementType: 1, textElement: { content: '@我', atType: 2, atNtUid: uid } });
  return { msgId, senderUid, peerUid: groupId, chatType: 2, msgTime: Date.now(), elements };
}
async function until(check, reason) {
  const deadline = Date.now() + 8000;
  while (!await check()) {
    assert.ok(Date.now() < deadline, reason);
    await delay(30);
  }
}
const live = session();
const mentioned = (eventId, senderUid) => ({
  eventId, senderUid, groupId, text: question, directed: true, wakeReason: 'mention'
});
const first = mentioned('103', a), second = mentioned('104', b);
const recall = input => live.recall(input, () => true);
const layers = body => web('layers', body);
const replay = async (expected, count) => {
  const fresh = session();
  try {
    assert.equal(fresh.calibrate(route, Date.now()), true);
    fresh.receive(frame('101', a, '这句仅用于测试。' + north));
    if (count === 2) fresh.receive(frame('102', b, west));
    await until(() => fresh.snapshot().queued === 0, 'redelivery not settled');
    assert.equal(fresh.snapshot()[expected], count);
  } finally {
    fresh.close();
  }
};

try {
  live.receive(frame('99', a, '校准前不应收件'));
  assert.equal(live.calibrate(route, Date.now()), true);
  live.receive(frame('100', uid, '本人消息不应收件'));
  live.receive({ ...frame('100', a, '别的群不应收件'), peerUid: '100002' });
  assert.equal(live.snapshot().queued, 0);
  assert.equal(requests, 0);
  const opening = frame('101', a, '这句仅用于测试。' + north);
  live.receive(opening);
  live.receive(opening);
  live.receive(frame('102', b, west));
  await until(() => live.snapshot().queued === 0, 'group bridge not drained');
  assert.equal(live.snapshot().accepted, 2);
  await until(async () => (await layers()).queue.done === 2, 'background selector not finished');
  const doc = await layers();
  assert.deepEqual(doc.social.map(row => row.text).sort(), [north, west].sort());
  assert.ok(doc.social.every(row => row.kind === 'group' && row.text === row.quote));
  assert.equal(doc.personal.length, 2);
  assert.equal((await web('memories?q=' + encodeURIComponent('北门'))).items.length, 0);
  const source = doc.social.find(row => row.text === north);
  const { account, group, speaker } = source;
  assert.notEqual(speaker, doc.social.find(row => row.text === west).speaker);
  for (const row of doc.social) {
    for (const id of [row.account, row.group, row.speaker, row.event_id]) assert.match(id, /^[a-f0-9]{64}$/);
  }
  await replay('duplicate', 1);
  await layers({ action: 'add', scope: 'personal', text: '私人称呼北斗' });
  await layers({ action: 'add', scope: 'group', account, group, text: '群里先说结论' });
  await layers({ action: 'add', scope: 'speaker', account, group, speaker, text: '喜欢短句' });

  live.receive(frame(first.eventId, a, question, true));
  live.receive(frame(second.eventId, b, question, true));
  await until(() => live.snapshot().queued === 0, 'mention receipts missing');
  await until(async () => (await layers()).queue.skipped === 2, 'questions should be skipped');
  const before = requests;
  for (const wrong of [
    { ...first, senderUid: b }, { ...first, groupId: '100002' }, { ...first, directed: false },
    { ...first, text: '改写检索内容' }, { ...first, wakeReason: 'keyword' }
  ]) assert.equal(await recall(wrong), '');
  assert.equal(requests, before);
  const one = await recall(first), two = await recall(second);
  assert.ok(one.includes(north) && one.includes('喜欢短句') && !one.includes(west));
  assert.ok(two.includes(west) && !two.includes('喜欢短句') && !two.includes(north));
  for (const result of [one, two]) {
    assert.ok(result.includes('群里先说结论'));
    assert.doesNotMatch(result, /私人|仅用于测试|u_Fixture|[a-f0-9]{64}/);
    assert.ok(!result.includes(marker));
  }

  const toggle = enabled => layers({ action: 'switch', account, group, enabled });
  await toggle(false);
  assert.equal(await recall(first), '');
  await toggle(true);
  assert.equal(await recall(first), one);
  await layers({ action: 'forget_group', id: source.id });
  assert.ok(!(await recall(first)).includes(north));
  assert.equal(await recall(second), two);
  const cleared = await layers({ action: 'forget_scope', account, group, confirm: true });
  assert.deepEqual(cleared.removed, { social: 1, persona: 2, events: 3 });
  await toggle(true);
  assert.equal(await recall(second), '');
  await replay('failed', 2);
  const remaining = await layers();
  assert.equal(remaining.social.length, 0);
  assert.deepEqual(remaining.persona.map(row => row.text), ['私人称呼北斗']);
  assert.equal(remaining.personal.length, 2);
} finally {
  live.close();
}
