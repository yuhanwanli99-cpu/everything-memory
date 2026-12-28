import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { createAutoReply } from '../src/auto-reply.js';
import { isQQChatFrame } from '../src/settings-host.js';
import { TEST_GROUP } from '../src/qq-reception.js';

const robot = 'u_AlphaFixture', peer = 'u_BetaFixture';
const claimName = 'longhun-next:claimAutoText';
const tick = () => new Promise(resolve => setImmediate(resolve));
function fixture(t, reply = () => ({ action: 'reply', text: '刚刚好' })) {
  let clock = 1800000000000, allowed = true;
  const owner = new EventEmitter(), bound = { uid: robot, ticket: 'test-ticket' };
  const packets = [], calls = [], logs = [], claims = new Map();
  const ipc = Object.assign(new EventEmitter(), {
    handle(name, fn) { if (claims.has(name)) throw Error('duplicate'); claims.set(name, fn); },
    removeHandler(name) { claims.delete(name); }
  });
  const original = (...args) => packets.push(args);
  const wc = Object.assign(new EventEmitter(), { id: 20, ipc, send: original, mainFrame: { url: 'app://./renderer/index.html#/main/message' } });
  const event = { sender: wc, senderFrame: wc.mainFrame };
  const api = createAutoReply({ getWindows: () => [{ webContents: wc }], allowChat: event => isQQChatFrame(event),
    now: () => clock, record: (...entry) => logs.push(entry) });
  t.after(() => api.stop());
  const status = () => api.snapshot(owner, bound);
  const last = () => api.summaryFor(bound);
  const start = (options, delayFor) => {
    api.start({ owner, bound, options, delayFor, authorize: () => allowed, makeJob(input, runtime) {
      calls.push(input);
      return { run: () => reply(input, runtime), cancel() {} };
    } });
    return status().calibration;
  };
  const msg = (id, text, own, patch) => ({ chatType: 2, peerUid: TEST_GROUP, senderUid: own ? robot : peer,
    msgId: id, msgTime: Math.floor(clock / 1000), elements: [
      ...(own ? [] : [{ elementType: 1, textElement: { content: '@测试', atType: 2, atNtUid: robot } }]),
      { elementType: 1, textElement: { content: text } }
    ], ...patch });
  const receive = (id, text = '今天好吗', patch) => wc.send('RM_IPCFROM_MAIN20', {},
    [{ cmdName: 'nodeIKernelMsgListener/onRecvMsg', payload: { msgList: [msg(id, text, false, patch)] } }]);
  const echo = (msgId, text, patch) => wc.send('IPC_DOWN_20', {},
    { cmdName: 'nodeIKernelMsgListener/onAddSendMsg', payload: { msgRecord: msg(msgId, text, true, patch) } });
  const ack = (callbackId, result = 0) => wc.send('RM_IPCFROM_MAIN20', { callbackId }, { result });
  const up = (cue, origin = event, msgId = '111') => wc.ipc.emit('RM_IPCFROM_RENDERER20', origin,
    { type: 'request', eventName: 'ntApi', peerId: 20, callbackId: 'calibration-id' },
    { cmdName: 'nodeIKernelMsgService/sendMsg', cmdType: 'invoke', payload: [{ msgId,
      peer: { chatType: 2, peerUid: TEST_GROUP, guildId: '' }, msgAttributeInfos: new Map(),
      msgElements: [{ elementType: 1, elementId: '', textElement: { content: cue } }] }, undefined] });
  function calibrate(...args) {
    const cue = start(...args); up(cue); ack('calibration-id'); echo('111', cue);
    assert.equal(status().phase, 'waiting');
  }
  const notices = () => packets.filter(a => a[0] === 'longhun-next:auto-ready');
  const claim = () => claims.get(claimName)(event, { nonce: notices().at(-1)[1] });
  const advance = ms => { clock += ms; };
  return { api, owner, bound, wc, event, original, start, calibrate, status, last, up, ack, echo, receive, claims, claim, msg,
    notices, advance, calls, logs, revoke() { allowed = false; } };
}

test('auto calibration requires the correct local top frame, request, callback and exact self echo; refuses nonzero result', t => {
  const x = fixture(t), cue = x.start();
  x.up(cue, { ...x.event, senderFrame: { url: x.wc.mainFrame.url } });
  x.ack('calibration-id'); x.echo('111', cue); x.receive('5');
  assert.equal(x.status().phase, 'calibrating'); assert.equal(x.calls.length, 0);
  x.up(cue); x.ack('wrong-id'); x.echo('222', cue); x.echo('111', cue, { peerUin: '987654321' });
  assert.equal(x.status().phase, 'calibrating');
  x.ack('calibration-id', 5);
  assert.equal(x.status(), null); assert.equal(x.last().lastCode, 'calibration_failed');
  assert.equal(x.wc.send, x.original); assert.equal(x.claims.size, 0);
  assert.equal(x.wc.ipc.listenerCount('RM_IPCFROM_RENDERER20'), 0);
});

test('continuous auto replies survive the third receipt and the old ten-minute limit; manual stop still detaches', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const x = fixture(t); x.calibrate();
  const elapse = ms => { x.advance(ms); t.mock.timers.tick(ms); };
  assert.equal(x.status().until, undefined);
  assert.equal(x.status().auto.limit, undefined);
  for (let i = 1; i <= 6; i++) {
    if (i === 4) elapse(570000); // 10 minutes since calibration, with the first three already confirmed.
    if (i === 5) elapse(24 * 60 * 60 * 1000);
    assert.equal(x.status().phase, 'waiting');
    x.receive(String(i)); x.receive(String(i)); x.receive('99');
    await tick(); assert.equal(x.notices().length, i);
    const job = x.claim(); assert.ok(job); assert.equal(x.claim(), null);
    x.echo(job.msgId, job.text); x.echo(job.msgId, job.text);
    assert.equal(x.status().auto.sent, i - 1);
    x.ack(job.callbackId); x.ack(job.callbackId); x.receive('99');
    await tick(); elapse(10000);
    assert.equal(x.status().auto.sent, i);
    assert.equal(x.status().phase, 'waiting');
    assert.equal(x.claims.size, 1);
    assert.equal(x.last(), undefined);
  }
  assert.equal(x.logs.filter(r => r[1] === 'autoReply').length, 6);
  assert.equal(x.logs.filter(r => r[1] === 'autoStopped').length, 0);
  x.api.stopFor(x.bound);
  assert.equal(x.status(), null);
  assert.deepEqual(x.last(), { sent: 6, skipped: 1, lastCode: 'stopped' });
  assert.equal(x.calls.length, 6); assert.equal(x.claims.size, 0);
  assert.equal(x.wc.send, x.original); assert.equal(x.owner.listenerCount('destroyed'), 0);
  x.receive('100'); await tick(); assert.equal(x.notices().length, 6);
  x.calibrate(); x.receive('1'); await tick();
  assert.equal(x.calls.length, 6, 'rearming the same login cannot replay an already handled id');
  assert.equal(x.status().auto.sent, 0);
});

test('a job started inside the old final 15 seconds can finish across the old deadline', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let finish;
  const x = fixture(t, () => new Promise(resolve => { finish = resolve; }));
  const elapse = ms => { x.advance(ms); t.mock.timers.tick(ms); };
  x.calibrate(); elapse(595000);
  x.receive('1'); await tick(); assert.equal(x.status().phase, 'drafting');
  elapse(6000);
  finish({ action: 'reply', text: '跨过十分钟照常回复' }); await tick();
  const job = x.claim(); assert.ok(job);
  x.ack(job.callbackId); x.echo(job.msgId, job.text);
  assert.equal(x.status().phase, 'waiting'); assert.equal(x.status().auto.sent, 1);
  assert.equal(x.notices().length, 1);
});

test('only calibration, unclaimed grants and claimed receipts have hard expirations', async t => {
  for (const phase of ['calibration', 'claim', 'receipt']) {
    const x = fixture(t);
    if (phase === 'calibration') { x.start(); assert.equal(x.status().until, 1800000120000); }
    else x.calibrate();
    if (phase === 'claim' || phase === 'receipt') {
      x.receive('1'); await tick();
      if (phase === 'receipt') { const p = x.claim(); x.ack(p.callbackId); }
    }
    x.advance({ calibration: 120000, claim: 3000, receipt: 15000 }[phase]);
    if (phase === 'claim') assert.equal(x.claim(), null);
    assert.equal(x.status(), null); assert.equal(x.claims.size, 0);
    assert.equal(x.last().lastCode, phase === 'calibration' ? 'calibration_failed' : 'unconfirmed');
    assert.equal(x.last().sent, 0); assert.ok(x.notices().length <= 1); assert.equal(x.wc.send, x.original);
  }
});

test('callback rejection, unknown callback shape or user stop after handoff never resend', async t => {
  for (const reason of [12, '0', 'stop']) {
    const x = fixture(t); x.calibrate(); x.receive('1'); await tick();
    const job = x.claim();
    if (reason === 'stop') x.api.stopFor(x.bound); else x.ack(job.callbackId, reason);
    x.ack(job.callbackId); x.echo(job.msgId, job.text); x.receive('2'); await tick();
    assert.equal(x.status(), null); assert.equal(x.notices().length, 1); assert.equal(x.last().sent, 0);
    assert.equal(x.last().lastCode, reason === 12 ? 'callback_failed' : 'unconfirmed');
  }
});

test('changed login authorization, owner/chat navigation or wrong page invalidate the last-moment claim', async t => {
  for (const risk of ['revoke', 'owner', 'closed', 'navigation', 'foreign']) {
    const x = fixture(t); x.calibrate(); x.receive('1'); await tick();
    const claim = x.claims.get(claimName), nonce = x.notices()[0][1];
    assert.equal(claim(x.event, { nonce, text: 'not allowed' }), null);
    if (risk === 'revoke') x.revoke();
    if (risk === 'owner') x.owner.emit('destroyed');
    if (risk === 'closed') x.wc.emit('render-process-gone');
    if (risk === 'navigation') x.wc.emit('did-navigate-in-page');
    if (risk === 'foreign') x.wc.mainFrame.url = 'https://example.invalid/#/main';
    assert.equal(claim(x.event, { nonce }), null, risk);
    assert.equal(x.logs.filter(r => r[1] === 'autoDispatch').length, 0);
  }
});

test('no automatic job for misdirected, quoted, stale, sensitive or control messages; invalid answers stop locally', async t => {
  const x = fixture(t, () => ({ action: 'reply', text: 'sk-FAKESENSITIVEVALUE' })); x.calibrate();
  x.receive('1', '龙魂测试-0123456789ab 你好'); x.receive('2', 'password=not-a-real-key');
  x.receive('3', '其他群', { peerUin: '61728493' }); x.receive('4', '引用', { elements: [{ elementType: 7, replyElement: {} }] });
  x.receive('5', '纯文本@', { elements: [{ elementType: 1, textElement: { content: '@测试' } }] });
  x.receive('6', '旧记录', { msgTime: 1 }); await tick();
  assert.equal(x.calls.length, 0);
  x.receive('7'); await tick();
  assert.equal(x.last().lastCode, 'invalid_reply'); assert.equal(x.notices().length, 0);
  assert.doesNotMatch(JSON.stringify(x.logs), /FAKESENSITIVEVALUE|password=|你好/);
});

test('no release after stop and immediate re-arm; a stale job cannot cancel or satisfy the new session', async t => {
  let finish;
  const x = fixture(t, () => new Promise(resolve => { finish = resolve; }));
  x.calibrate(); x.receive('8'); await tick(); x.api.stopFor(x.bound); x.calibrate();
  finish({ action: 'reply', text: '过时的答案' }); await tick();
  assert.equal(x.status().phase, 'waiting'); assert.equal(x.notices().length, 0);
  assert.equal(x.status().auto.sent, 0); assert.equal(x.claims.size, 1);
});

test('group selection before calibration is allowed, subframe navigation is ignored, leaving the calibrated chat stops', t => {
  const x = fixture(t), cue = x.start();
  x.wc.emit('did-start-navigation', {}, 'app://./index.html#/main/message', true, true);
  x.wc.emit('did-navigate-in-page', {}, 'app://./index.html#/main/message', true);
  x.up(cue); x.ack('calibration-id'); x.echo('111', cue);
  assert.equal(x.status().phase, 'waiting');
  x.wc.emit('did-start-navigation', {}, 'about:blank', false, false);
  x.wc.emit('did-navigate-in-page', {}, 'about:blank', false);
  x.owner.emit('did-start-navigation', { isMainFrame: false });
  assert.equal(x.status().phase, 'waiting');
  x.wc.emit('did-start-navigation', {}, { isMainFrame: true });
  assert.equal(x.status(), null); assert.equal(x.wc.send, x.original);
  assert.equal(x.wc.listenerCount('did-navigate-in-page'), 0);
});

test('losing the last candidate while calibrating ends the run immediately, not after a silent timeout', t => {
  const x = fixture(t); x.start(); x.wc.emit('destroyed');
  assert.equal(x.status(), null); assert.equal(x.last().lastCode, 'calibration_failed');
  assert.equal(x.wc.send, x.original);
});

test('model cooldown skips a mention without replay and a later eligible mention still proceeds', async t => {
  let n = 0;
  const x = fixture(t, () => { if (!n++) throw Object.assign(Error('rate'), { code: 'V2_ACTOR_COOLDOWN' });
    return { action: 'reply', text: '没问题' }; });
  x.calibrate(); x.receive('1'); await tick();
  assert.equal(x.status().auto.skipped, 1); assert.equal(x.status().auto.lastCode, 'cooldown');
  x.advance(10000); x.receive('1'); x.receive('2'); await tick();
  assert.equal(x.notices().length, 1); assert.equal(x.calls.length, 2);
});

const eventFrame = (name, records) => ({ cmdName: 'nodeIKernelMsgListener/' + name,
  payload: name === 'onAddSendMsg' ? { msgRecord: records[0] } : { msgList: records } });
const batch = (x, ...frames) => x.wc.send('RM_IPCFROM_MAIN20', {}, frames);
const codes = x => x.logs.filter(r => r[1] === 'autoCalibration').map(r => r[3]);

test('all three scoped same-account calibration echo forms work beyond frame zero, with either proof ordering', async t => {
  for (const [name, source] of [['onAddSendMsg', 'echo_add'], ['onRecvMsg', 'echo_recv'], ['onRecvActiveMsg', 'echo_active']]) {
    for (const ackFirst of [true, false]) {
      const x = fixture(t), cue = x.start(); x.up(cue);
      if (ackFirst) x.ack('calibration-id');
      const proof = x.msg('111', cue, true);
      const records = name === 'onAddSendMsg' ? [proof] : [x.msg('999', '无关消息', false), proof];
      batch(x, {}, eventFrame(name, records), eventFrame('onRecvMsg', [x.msg('888', '校准以前的消息', false)]));
      if (!ackFirst) { assert.equal(x.status().phase, 'calibrating'); x.ack('calibration-id'); }
      assert.equal(x.status().phase, 'waiting', name); assert.ok(codes(x).includes(source));
      assert.equal(codes(x).filter(code => code === 'same_message').length, 1);
      assert.equal(codes(x).filter(code => code === 'callback_and_echo').length, 1);
      await tick(); assert.equal(x.calls.length, 0, 'no pre-calibration input is replayed');
      batch(x, {}, eventFrame('onRecvActiveMsg', [proof, x.msg('555', '新的一条', false)]));
      await tick(); assert.equal(x.calls.length, 1); assert.equal(x.calls[0].text, '新的一条');
      assert.ok(!JSON.stringify(codes(x)).includes(cue));
    }
  }
});

test('an early self echo is metadata only until a timely same-window, same-id request and new successful callback arrive', t => {
  const x = fixture(t), cue = x.start();
  batch(x, eventFrame('onRecvActiveMsg', [x.msg('111', cue, true)]));
  x.ack('calibration-id');
  assert.deepEqual(codes(x), ['echo_before_request']); assert.equal(x.claims.size, 0);
  x.advance(1200); x.up(cue);
  assert.equal(x.status().phase, 'calibrating'); assert.equal(x.status().auto.lastCode, 'waiting_callback');
  x.ack('calibration-id'); assert.equal(x.status().phase, 'waiting');
  assert.deepEqual(codes(x), ['echo_before_request', 'request', 'echo_active', 'same_message', 'result_zero', 'callback_and_echo']);
});

test('an early echo never crosses windows, navigation, an expired lease, a missing or mismatched request ID, or a fresh arm', t => {
  for (const variant of ['differentWindow', 'navigation', 'expired', 'noRequestId', 'differentId', 'rearmed']) {
    const x = fixture(t); let cue = x.start();
    if (variant === 'differentWindow') {
      const ipc = Object.assign(new EventEmitter(), { handle() {}, removeHandler() {} });
      const wc = Object.assign(new EventEmitter(), { id: 23, mainFrame: { url: x.wc.mainFrame.url }, ipc, send() {} });
      x.api.watch({ webContents: wc });
      wc.send('RM_IPCFROM_MAIN23', {}, eventFrame('onAddSendMsg', [x.msg('111', cue, true)]));
    } else x.echo(variant === 'differentId' ? '222' : '111', cue);
    if (variant === 'navigation') x.wc.emit('did-navigate-in-page', {}, 'app://./index.html#/main/message', true);
    if (variant === 'expired') x.advance(2000);
    if (variant === 'rearmed') { x.api.stopFor(x.bound); cue = x.start(); }
    x.up(cue, x.event, variant === 'noRequestId' ? '' : '111'); x.ack('calibration-id');
    assert.equal(x.status().phase, 'calibrating', variant); assert.equal(x.claims.size, 0);
    assert.equal(codes(x).includes('same_message'), false);
  }
});

test('calibration rejects wrong scope, conflicting group fields, invalid or wrong IDs, altered text and messages from before the run', t => {
  const x = fixture(t), cue = x.start(); x.advance(5000); x.up(cue); x.ack('calibration-id');
  for (const patch of [{ msgId: '222' }, { msgId: '222' }, { msgId: '0' }, { peerUid: '9900009902' },
    { peerUin: '9900009902' }, { senderUid: peer }, { chatType: 1 }, { msgTime: 1799999999 }, { msgTime: 1800000002 },
    { elements: [{ elementType: 1, textElement: { content: cue + ' ' } }] }]) {
    batch(x, eventFrame('onRecvMsg', [x.msg('111', cue, true, patch)]));
    assert.equal(x.status().phase, 'calibrating');
  }
  for (const code of ['echo_id_mismatch', 'echo_id_invalid', 'echo_time_rejected', 'echo_shape_rejected']) {
    assert.equal(codes(x).filter(item => item === code).length, 1, code);
  }
  assert.doesNotMatch(JSON.stringify(codes(x)), /111|222|9900009902|龙魂|u_/);
  x.echo('111', cue, { msgTime: 1800000004 });
  assert.equal(x.status().phase, 'waiting', 'allow one second of QQ clock skew within this run');
});

test('frame/record work is capped per packet and a malformed first frame cannot hide a later acceptable record', t => {
  const x = fixture(t), cue = x.start(); x.up(cue); x.ack('calibration-id');
  const matching = eventFrame('onAddSendMsg', [x.msg('111', cue, true)]);
  batch(x, ...Array(16).fill(null), matching); assert.equal(x.status().phase, 'calibrating');
  batch(x, eventFrame('onRecvActiveMsg', Array(30).fill(null)), matching); assert.equal(x.status().phase, 'calibrating');
  batch(x, null, { get cmdName() { throw Error('do not evaluate accessors'); } }, matching);
  assert.equal(x.status().phase, 'waiting');
});

test('without a verified matching outbound packet, receive-list echoes cannot complete delivery', async t => {
  const x = fixture(t); x.calibrate(); x.receive('9'); await tick();
  const job = x.claim(), proof = x.msg(job.msgId, job.text, true);
  x.ack(job.callbackId);
  batch(x, eventFrame('onRecvActiveMsg', [proof]), eventFrame('onRecvMsg', [proof]));
  assert.equal(x.status().phase, 'sending'); assert.equal(x.status().auto.sent, 0);
  batch(x, {}, eventFrame('onAddSendMsg', [proof]));
  assert.equal(x.status().phase, 'waiting'); assert.equal(x.status().auto.sent, 1);
});

test('timeout audit names only the missing calibration proof, without including cue, callback or message IDs', t => {
  for (const reason of ['request', 'both', 'echo', 'callback']) {
    const x = fixture(t), cue = x.start();
    if (reason !== 'request') x.up(cue);
    if (reason === 'echo') x.ack('calibration-id');
    if (reason === 'callback') x.echo('111', cue);
    x.advance(120000); assert.equal(x.status(), null); assert.equal(x.last().lastCode, 'calibration_failed');
    assert.equal(codes(x).at(-1), 'timeout_waiting_' + reason);
    assert.equal(x.last().detailCode, 'AUTO_CAL_NO_' + reason.toUpperCase());
    assert.doesNotMatch(JSON.stringify(x.logs.map(r => r.slice(1))), /111|calibration-id|龙魂|u_/);
  }
});

// These are events on a mock EventEmitter, not calls into an installed copy of QQ.
function wire(x, job, { viaWindow = false, origin = x.event, edit = () => {} } = {}) {
  const meta = { eventName: 'ntApi', peerId: 20, type: 'request', callbackId: job.callbackId };
  const body = { msgId: job.msgId, peer: { chatType: 2, peerUid: TEST_GROUP, guildId: '' }, msgAttributeInfos: new Map(),
    msgElements: [{ elementType: 1, elementId: '', textElement: { content: job.text } }] };
  const frame = { cmdName: 'nodeIKernelMsgService/sendMsg', cmdType: 'invoke', payload: [body, undefined] };
  edit(body, meta, frame);
  if (viaWindow) x.wc.emit('ipc-message', origin, 'RM_IPCFROM_RENDERER20', meta, frame);
  else x.wc.ipc.emit('RM_IPCFROM_RENDERER20', origin, meta, frame);
}

const deliveryCodes = x => x.logs.filter(r => r[1] === 'autoDeliveryCheck').map(r => r[3]);

test('verified outbound + matching self record + QQ callback can arrive in either order and count exactly once', async t => {
  for (const name of ['onRecvActiveMsg', 'onRecvMsg']) for (const order of ['wire-first', 'wire-last', 'callback-last']) {
    const x = fixture(t); x.calibrate(); x.advance(4000); x.receive('7'); await tick(); const job = x.claim();
    const proof = x.msg(job.msgId, job.text, true, { msgTime: 1800000003 });
    if (order !== 'wire-last') wire(x, job, { viaWindow: name === 'onRecvMsg' });
    if (order !== 'callback-last') x.ack(job.callbackId);
    batch(x, {}, eventFrame(name, [proof, x.msg('88', '忙时不应追加', false)]));
    if (order === 'wire-last') { assert.equal(x.status().auto.sent, 0); wire(x, job); }
    if (order === 'callback-last') { assert.equal(x.status().auto.sent, 0); x.ack(job.callbackId); }
    x.ack(job.callbackId); x.echo(job.msgId, job.text); await tick();
    assert.equal(x.status().phase, 'waiting'); assert.equal(x.status().auto.sent, 1);
    assert.equal(x.status().auto.skipped, 1); assert.equal(x.notices().length, 1);
    assert.equal(x.logs.filter(r => r[1] === 'autoReply').length, 1);
    assert.equal(deliveryCodes(x).filter(c => c === 'wire_matched').length, 1);
    assert.equal(x.wc.listenerCount('ipc-message'), 0);
    assert.equal(x.wc.ipc.listenerCount('RM_IPCFROM_RENDERER20'), 0);
    assert.ok(!JSON.stringify(x.logs).includes(job.msgId)); assert.ok(!JSON.stringify(x.logs).includes(job.text));
  }
});

test('a claim and zero callback without a valid echo always stop unconfirmed, with a bounded reason and no retry', async t => {
  for (const [reason, patch] of [
    ['NO_ECHO', null], ['TEXT_MISMATCH', { elements: [{ elementType: 1, textElement: { content: '别的回复' } }] }],
    ['ID_MISMATCH', { msgId: '444333111' }], ['TIME_MISMATCH', { msgTime: 1800000001 }], ['SHAPE_MISMATCH', { elements: [] }],
    ['NO_ECHO', { peerUid: '123456789' }], ['NO_ECHO', { senderUid: peer }], ['NO_ECHO', { chatType: 1 }],
    ['NO_WIRE', null], ['LIST_ONLY', {}]
  ]) {
    const x = fixture(t); x.calibrate(); x.advance(5000); x.receive('42'); await tick(); const job = x.claim();
    if (!['NO_WIRE', 'LIST_ONLY'].includes(reason)) wire(x, job);
    x.ack(job.callbackId);
    if (patch) batch(x, eventFrame('onRecvMsg', [x.msg(job.msgId, job.text, true, patch)]));
    x.advance(15001); assert.equal(x.status(), null);
    assert.equal(x.last().lastCode, 'unconfirmed'); assert.equal(x.last().sent, 0);
    assert.equal(x.last().detailCode, 'AUTO_SEND_' + reason);
    assert.equal(deliveryCodes(x).at(-1), 'AUTO_SEND_' + reason);
    assert.equal(x.notices().length, 1); assert.equal(x.wc.listenerCount('ipc-message'), 0);
    assert.equal(x.wc.ipc.listenerCount('RM_IPCFROM_RENDERER20'), 0);
  }
});

test('correlated but modified send requests are not accepted; unrelated frames cannot provide the missing proof', async t => {
  for (const edit of [b => { b.peer.peerUid = '123456'; }, b => { b.msgId = '7000000000000000000'; },
    b => { b.msgElements[0].textElement.content = '不能替换'; }, b => { b.msgElements[0].textElement.atType = 2; },
    b => { b.msgAttributeInfos.set('extra', true); }, (_, m) => { m.peerId = 99; }]) {
    const x = fixture(t); x.calibrate(); x.receive('11'); await tick(); const job = x.claim();
    wire(x, job, { origin: { sender: x.wc, senderFrame: { url: 'https://fixture.invalid' } } });
    wire(x, job, { edit: (_, meta) => { meta.callbackId = 'other'; } });
    assert.equal(x.status().phase, 'sending'); assert.deepEqual(deliveryCodes(x), []);
    wire(x, job, { edit }); x.ack(job.callbackId); x.echo(job.msgId, job.text);
    assert.equal(x.status(), null); assert.equal(x.last().detailCode, 'AUTO_SEND_WIRE_MISMATCH');
    assert.equal(x.last().sent, 0); assert.equal(x.notices().length, 1);
  }
});

test('no-claim timeout fires at three seconds without new events, and claiming leaves only the original receipt deadline', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  for (const take of [false, true]) {
    const x = fixture(t); x.calibrate(); x.receive('1'); await tick();
    const elapse = ms => { x.advance(ms); t.mock.timers.tick(ms); };
    elapse(2500);
    if (take) assert.ok(x.claim());
    elapse(500);
    if (take) {
      assert.equal(x.last(), undefined);
      elapse(11999); assert.equal(x.last(), undefined); elapse(1);
    }
    assert.equal(x.last().lastCode, 'unconfirmed');
    assert.equal(x.last().detailCode, take ? 'AUTO_SEND_NO_CALLBACK' : 'AUTO_SEND_NO_CLAIM');
    assert.equal(x.notices().length, 1);
  }
});

const queued = {queue:true, memory:true, tools:false};
test('opt-in queue serializes eligible mentions, dedupes before enqueue and commits only after delivery', async t => {
  const commits = [];
  const x = fixture(t, input => ({action:'reply',text:'回复'+input.eventId,afterReceipt(){commits.push(input.eventId);return {archived:true};}}));
  x.calibrate(queued); x.receive('10'); await tick();
  x.receive('11'); x.receive('11'); x.receive('12'); x.receive('13'); await tick();
  assert.equal(x.calls.length,1); assert.equal(x.status().auto.queued,2); assert.equal(x.status().auto.overflow,1);
  const job=x.claim(); x.ack(job.callbackId); await tick(); assert.deepEqual(commits,[]); assert.equal(x.calls.length,1);
  x.echo(job.msgId,job.text); await tick();
  assert.deepEqual(commits,['10']); assert.deepEqual(x.calls.map(v=>v.eventId),['10','11']);
  const next=x.claim(); x.ack(next.callbackId,1); await tick();
  assert.equal(x.last().queued,0); assert.deepEqual(commits,['10']); assert.equal(x.calls.length,2);
});

test('queued work rechecks authorization after cooldown and cannot survive session stop', async t => {
  t.mock.timers.enable({apis:['setTimeout']});
  for(const reason of ['run','revoke','stop']) {
    const x=fixture(t); let delay=150;
    x.calibrate(queued,()=>delay); x.receive('20'); await tick();
    assert.equal(x.status().auto.queued,1); assert.equal(x.calls.length,0);
    if(reason==='revoke') x.revoke(); if(reason==='stop') x.api.stopFor(x.bound);
    delay=0; x.advance(150); t.mock.timers.tick(150); await tick();
    assert.equal(x.calls.length,reason==='run'?1:0);
    if(reason!=='run') assert.equal(x.status(),null);
    x.api.stop();
  }
});
