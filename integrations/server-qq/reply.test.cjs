'use strict';

// All windows, events, messages and responses below are synthetic.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { createReplies } = require('./reply.cjs');

const account = 'u_TestQQAccount', speaker = 'u_TestQQSender', group = '12345678';
const message = updates => ({
  account, speaker, group, event_id: '7300000000000000001', mention: true,
  time: Math.floor(Date.now() / 1000), text: '周六读书会还参加吗？', ...updates,
});
const direct = () => message({ group: '', mention: undefined, direct: true, uin: '1234567' });
const wcAt = (id, url = 'app://qqnt/index.html#/main/message') => ({
  id, isDestroyed: () => false, mainFrame: { url, routingId: id + 100, processId: 1 }, ipc: new EventEmitter(),
});

function setup(options = {}) {
  const wc = wcAt(42), calls = [], counts = [], windows = [wc], current = { uid: account };
  const adapter = createReplies({
    current: () => current.uid, count: key => counts.push(key), windows: () => windows.values(),
  });
  const down = (meta, packet, receiver = wc) =>
    adapter.observe(receiver, 'RM_IPCFROM_MAIN' + receiver.id, [meta, packet]);
  const ack = (meta, response, receiver) => down({ callbackId: meta.callbackId }, response, receiver);
  const echo = (body, changes, receiver) => down({}, {
    cmdName: 'nodeIKernelMsgListener/onAddSendMsg', payload: { msgRecord: {
      msgId: body.msgId, senderUid: account, elements: body.msgElements,
      ...body.peer, msgTime: Math.floor(Date.now() / 1000), ...changes,
    } },
  }, receiver);
  const emit = (e, meta, packet) => {
    const [body] = packet.payload;
    calls.push({ e, meta, packet, body });
    if (options.onCall) return options.onCall({ meta, packet, body, echo, ack, calls });
    if (packet.cmdName === 'nodeIKernelBuddyService/isBuddy') return ack(meta, true);
    echo(body);
    ack(meta, [{ result: 0 }]);
  };
  if (!options.noListener) wc.ipc.on('RM_IPCFROM_RENDERER42', emit);
  return { wc, ...adapter, counts, calls, current, windows, ack, echo, down };
}

test('group sends one plain text to the original mentioned peer only, with callback and echo', async () => {
  const f = setup(), input = message();
  const send = await f.prepare(f.wc, input);
  input.group = '87654321';
  assert.equal(await f.prepare(f.wc, message()), null);
  const text = '我周六会来。';
  const results = await Promise.all([send(text, '00000000'), send(text)]);
  assert.deepEqual(results, [true, false]);
  assert.equal(f.calls.length, 1);
  const { e, meta, body, packet } = f.calls[0];
  assert.equal(e.sender, f.wc);
  assert.equal(e.senderFrame, f.wc.mainFrame);
  assert.equal(meta.eventName, 'ntApi');
  assert.equal(meta.peerId, f.wc.id);
  assert.equal(packet.cmdName, 'nodeIKernelMsgService/sendMsg');
  assert.equal(packet.cmdType, 'invoke');
  assert.deepEqual(packet.payload, [body, undefined]);
  assert.match(body.msgId, /^7\d{18}$/);
  assert.deepEqual(body.peer, { chatType: 2, peerUid: group, guildId: '' });
  assert.deepEqual(body.msgElements, [{ elementType: 1, elementId: '', textElement: { content: text } }]);
  assert.deepEqual(body.msgAttributeInfos, new Map());
  assert.deepEqual(f.counts.sort(), ['route_echo', 'route_receipt']);
});

test('friendship is strictly checked by UID both before generation and before delivery', async () => {
  const f = setup();
  const send = await f.prepare(f.wc, direct());
  assert.equal(f.calls.length, 1);
  assert.equal(await send('好的'), true);
  assert.deepEqual(f.calls.map(c => c.packet.cmdName), [
    'nodeIKernelBuddyService/isBuddy', 'nodeIKernelBuddyService/isBuddy', 'nodeIKernelMsgService/sendMsg',
  ]);
  for (const { body } of f.calls.slice(0, 2)) assert.deepEqual(body, { uid: speaker });
  assert.deepEqual(f.calls[2].body.peer, { chatType: 1, peerUid: speaker, guildId: '' });
});

test('legacy QQ IPC is selected only in the absence of the native RM listener', async () => {
  const f = setup({ noListener: true }), calls = [];
  f.wc.ipc.on('IPC_UP_42', (_event, meta, packet) => {
    calls.push({ meta, packet });
    const [command, body] = packet;
    if (command.endsWith('/isBuddy')) return f.ack(meta, true);
    f.ack(meta, { result: 0 });
    f.echo(body);
  });
  const send = await f.prepare(f.wc, direct());
  assert.equal(await send('明白'), true);
  assert.equal(calls.length, 3);
  assert.equal(calls[0].meta.eventName, 'ns-ntApi-42');
  assert.deepEqual(calls[0].packet, ['nodeIKernelBuddyService/isBuddy', { uid: speaker }, null]);
  assert.equal(calls[2].packet[0], 'nodeIKernelMsgService/sendMsg');
  assert.equal(calls[2].packet[1].peer.peerUid, speaker);

  const g = setup();
  let duplicate = false;
  g.wc.ipc.on('IPC_UP_42', () => { duplicate = true; });
  assert.equal(await (await g.prepare(g.wc, message()))('收到'), true);
  assert.equal(duplicate, false);
});

test('unknown, nonfriend, contradictory or changed friendship never authorizes a direct response', async () => {
  for (const result of [false, 0, 1, 'true', {}, { result: 0 }, { result: 1, isBuddy: true },
    { uid: account, isBuddy: true }, [true, false]]) {
    const f = setup({ onCall: ({ meta, ack }) => ack(meta, result) });
    assert.equal(await f.prepare(f.wc, direct()), null);
    assert.deepEqual(f.counts, ['route_no_friend']);
  }
  const f = setup({ onCall: ({ meta, ack, calls }) => ack(meta, calls.length === 1) });
  const send = await f.prepare(f.wc, direct());
  assert.equal(await send('不该发出'), false);
  assert.equal(f.calls.length, 2);
});

test('ordinary group messages, stale, self and malformed events never reach QQ', async () => {
  const f = setup();
  for (const changes of [
    { mention: false }, { mention: 'true' }, { direct: true }, { group: '' }, { group: speaker },
    { account: speaker }, { speaker: account }, { event_id: 'not-an-id' },
    { time: message().time - 121 }, { time: message().time + 10 }, { text: '' },
  ]) assert.equal(await f.prepare(f.wc, message(changes)), null);
  assert.equal(f.calls.length, 0);
});

test('only trusted active chat windows can submit, with fallback to an attached same-session main', async () => {
  const f = setup(), elsewhere = wcAt(61, 'app://qqnt/index.html#/setting');
  elsewhere.session = f.wc.session = {};
  const send = await f.prepare(elsewhere, message());
  assert.equal(await send('好的'), true);
  assert.equal(f.calls[0].e.sender, f.wc);
  elsewhere.session = {};
  assert.equal(await f.prepare(elsewhere, message({ event_id: '2' })), null);
  assert.equal(f.counts.at(-1), 'route_no_window');
  f.wc.mainFrame.url = 'https://example.invalid/index.html#/main';
  assert.equal(await f.prepare(f.wc, message({ event_id: '3' })), null);
  const other = setup({ noListener: true });
  assert.equal(await other.prepare(other.wc, message()), null);
  assert.deepEqual(other.counts, ['route_no_api']);
});

test('logout, window destruction, account change and navigation cancel pending generation', async () => {
  for (const invalidate of [
    f => f.reset(), f => { f.wc.isDestroyed = () => true; }, f => { f.current.uid = 'u_Another'; },
    f => { f.wc.mainFrame.url = 'app://qqnt/index.html#/setting'; },
    f => { f.wc.mainFrame = { ...f.wc.mainFrame }; },
  ]) {
    const f = setup(), send = await f.prepare(f.wc, message());
    invalidate(f);
    assert.equal(await send('好的'), false);
    assert.equal(f.calls.length, 0);
  }
});

test('invalid or sensitive text consumes the grant without emitting', async () => {
  for (const text of ['', ' ', '甲'.repeat(1501), 'x\u202ex', '密码是abcde', '[CQ:at,qq=all]', { content: 'x' }]) {
    const f = setup(), send = await f.prepare(f.wc, message());
    assert.equal(await send(text), false);
    assert.equal(await send('好的'), false);
    assert.equal(f.calls.length, 0);
  }
});

test('mismatched callbacks, another window or partial echoes cannot count as delivery', async () => {
  const f = setup({ onCall: ({ meta, ack, body, echo }) => {
    ack(meta, 0, wcAt(42));
    ack({ callbackId: 'wrong' }, 0);
    ack(meta, { result: 0 });
    for (const patch of [
      { senderUid: speaker }, { peerUid: '123456789' }, { elements: [] },
      { msgId: '1' }, { sendStatus: 3 }, { chatType: 1 }, { msgTime: 1 },
    ]) echo(body, patch);
    echo(body, {}, wcAt(42));
  } });
  const send = await f.prepare(f.wc, message());
  const pending = send('早上好');
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(f.counts, ['route_receipt']);
  f.reset();
  assert.equal(await pending, false);
  assert.equal(await send('不重复'), false);
  assert.equal(f.calls.length, 1);
});

test('negative receipt wins over echo, ambiguous timeouts do not trigger a retry', async t => {
  const refused = setup({ onCall: ({ meta, ack, body, echo }) => { echo(body); ack(meta, { result: 1 }); } });
  assert.equal(await (await refused.prepare(refused.wc, message()))('收到'), false);
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const f = setup({ onCall() {} });
  const send = await f.prepare(f.wc, message());
  const response = send('收到');
  await new Promise(resolve => setImmediate(resolve));
  t.mock.timers.tick(15001);
  assert.equal(await response, false);
  assert.equal(await send('仍未收到'), false);
  assert.deepEqual(f.counts, ['route_timeout']);
  assert.equal(f.calls.length, 1);
});
