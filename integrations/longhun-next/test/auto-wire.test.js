import test from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { parseAutoCalibration, autoCallbackCode, validAutoText } from '../src/auto-wire.js';

const code = await readFile(new URL('../src/preload.js', import.meta.url), 'utf8');
const group = '9900009901', cue = '龙魂校准-012345abcdef', up = 'RM_IPCFROM_RENDERER4';
const ready = 'longhun-next:auto-ready', claim = 'longhun-next:claimAutoText';
const msgId = '7123456789012345678';
function packet() {
  const body = { msgId, peer: { chatType: 2, peerUid: group, guildId: '' },
    msgElements: [{ elementType: 1, elementId: '', textElement: { content: cue } }], msgAttributeInfos: new Map() };
  return [{ type: 'request', callbackId: 'fixture-1', eventName: 'ntApi', peerId: 4 },
    { cmdName: 'nodeIKernelMsgService/sendMsg', cmdType: 'invoke', payload: [body, undefined] }];
}
const parse = args => parseAutoCalibration(4, up, args, cue);

test('auto calibration accepts only the current exact QQ group and cue and never retains a send template', () => {
  const args = packet();
  assert.deepEqual(parse(args), { callbackId: 'fixture-1', msgId });
  const body = args[1].payload[0];
  for (const bad of [undefined, '', '0', 0, '0101', '12.3', 'a', Number.MAX_SAFE_INTEGER + 1, {}, null]) {
    body.msgId = bad;
    assert.deepEqual(parse(args), { callbackId: 'fixture-1', msgId: null });
  }
  body.msgId = 123n;
  assert.equal(parse(args).msgId, '123');
  delete body.msgId; delete body.msgAttributeInfos; delete body.peer.guildId;
  assert.deepEqual(parse(args), { callbackId: 'fixture-1', msgId: null });
  assert.equal(parseAutoCalibration(3, up, args, cue), null);
  assert.equal(parseAutoCalibration(4, 'IPC_UP_4', args, cue), null);
  assert.equal(parseAutoCalibration(4, up, args, '龙魂校准-000000000000'), null);
  assert.equal(parseAutoCalibration(4, up, args, ''), null);
});

test('auto calibration rejects route drift, non-text content, mention tricks, and getters', () => {
  for (const mutate of [
    a => a.push(null), a => { a[0].peerId = 5; }, a => { a[0].type = 'invoke'; },
    a => { a[0].callbackId = ''; }, a => { a[0].eventName = 'ns-ntApi'; }, a => { a[0].other = 1; },
    a => { a[1].cmdName += 'Extra'; }, a => { a[1].cmdType = 'send'; }, a => { a[1].alternative = true; },
    a => { a[1].payload[1] = null; }, a => { delete a[1].payload[1]; }, a => { a[1].payload.push('extra'); },
    (_, b) => { b.peer.peerUid = '123456'; }, (_, b) => { b.peer.chatType = 1; }, (_, b) => { b.peer.guildId = 'unexpected'; },
    (_, b) => { b.peer.peerUin = '123456'; }, (_, b) => { b.msgElements.push(b.msgElements[0]); },
    (_, b) => { b.msgElements[0].picElement = {}; }, (_, b) => { b.msgElements[0].elementType = 7; },
    (_, b) => { b.msgElements[0].textElement.atType = 2; }, (_, b) => { b.msgElements[0].textElement.atNtUid = 'u_fixture'; },
    (_, b) => { b.msgElements[0].textElement.content = cue + ' hello'; },
    (_, b) => { Object.defineProperty(b.peer, 'peerUid', { get() { throw Error('must not execute getter'); } }); }
  ]) {
    const args = packet(); mutate(args, args[1].payload[0]);
    assert.equal(parse(args), null, String(mutate));
  }
});

test('only integer QQ callback codes from known wrappers count as receipts', () => {
  for (const value of [0, { result: 0, errMsg: '' }, { result: { result: 0 } }, [0], [{ result: 0 }]]) {
    assert.equal(autoCallbackCode(value), 0);
  }
  assert.equal(autoCallbackCode({ result: -100 }), -100);
  for (const value of [null, true, '0', NaN, Infinity, 0.5, [], [0, 0], { code: 0 }, { result: '0' },
    { get result() { throw Error('getter'); } }, Object.create({ result: 0 })]) assert.equal(autoCallbackCode(value), null);
});

function sandbox({ main = true, send = true, respond, rejectSend = false } = {}) {
  const listeners = new Map(), claims = [], sent = [];
  let api, now = 100000;
  const ipcRenderer = {
    on: (name, fn) => listeners.set(name, fn),
    invoke: async (channel, data) => {
      claims.push({ channel, data: structuredClone(data) });
      if (channel === claim) {
        const job = { nonce: data.nonce, webContentsId: 4, groupId: group, callbackId: randomUUID(), msgId,
          text: '简短答复', expiresAt: now + 3000 };
        return respond ? respond(job, n => { now += n; }) : job;
      }
    }
  };
  if (send) ipcRenderer.send = (...args) => { sent.push(structuredClone(args)); if (rejectSend) throw Error('delivery uncertain'); };
  vm.runInNewContext(code, { process: { isMainFrame: main }, Date: { now: () => now }, require: name => {
    assert.equal(name, 'electron');
    return { ipcRenderer, contextBridge: { exposeInMainWorld(label, value) { assert.equal(label, 'longhunNext'); api = value; } } };
  } });
  return { api, handle: listeners.get(ready), cancel: listeners.get('longhun-next:auto-cancel'), claims, sent };
}

test('preload exposes no native send or claim API and registers the private listener only in a capable main frame', async () => {
  assert.equal(sandbox({ main: false }).api, undefined);
  assert.equal(sandbox({ main: false }).handle, undefined);
  assert.equal(sandbox({ send: false }).handle, undefined);
  const s = sandbox();
  assert.equal(typeof s.handle, 'function');
  assert.deepEqual(Object.keys(s.api).filter(k => /auto|send|claim/i.test(k)).sort(), ['startAutoReception', 'testAutoModel']);
  const options = { ticket: 'fixture', confirm: true, groupId: group };
  await s.api.startAutoReception(options);
  assert.deepEqual(s.claims, [{ channel: 'longhun-next:startAutoReception', data: options }]);
  assert.equal(s.sent.length, 0);
});

test('one private one-shot claim produces exactly one fixed RM request; uncertain delivery is never retried', async () => {
  for (const rejectSend of [false, true]) {
    const s = sandbox({ rejectSend });
    const nonce = randomUUID();
    await Promise.all([s.handle({ senderId: 0 }, nonce), s.handle({}, nonce)]);
    await s.handle({}, nonce);
    assert.deepEqual(s.claims, [{ channel: claim, data: { nonce } }]);
    assert.equal(s.sent.length, 1);
    const [channel, meta, frame] = s.sent[0];
    assert.equal(channel, up);
    const expected = packet(); expected[0].callbackId = meta.callbackId;
    expected[1].payload[0].msgElements[0].textElement.content = '简短答复';
    assert.deepEqual([meta, frame], expected);
    await s.handle({}, randomUUID()); // A new nonce must not be enough to resend the same message id.
    assert.equal(s.sent.length, 1);
  }
});

test('expired, invalid or widened jobs never cross into native transport', async () => {
  const safe = sandbox();
  await safe.handle({ senderId: 12 }, randomUUID());
  await safe.handle({}, 'bad-nonce');
  await safe.handle({}, randomUUID(), {});
  assert.equal(safe.claims.length, 0);
  for (const respond of [
    () => null, () => { throw Error('stopped'); }, j => ({ ...j, nonce: randomUUID() }), j => ({ ...j, webContentsId: -1 }),
    j => ({ ...j, groupId: '22334455' }), j => ({ ...j, callbackId: 'invalid' }), j => ({ ...j, msgId: '712345' }),
    j => ({ ...j, cmdName: 'other' }), j => ({ ...j, expiresAt: 100000 }), j => ({ ...j, expiresAt: 103001 }),
    j => ({ ...j, expiresAt: 100000.5 }), (j, tick) => { tick(3001); return j; },
    j => ({ ...j, get text() { throw Error('getter'); } })
  ]) {
    const s = sandbox({ respond }), nonce = randomUUID();
    await s.handle({}, nonce); await s.handle({}, nonce);
    assert.equal(s.claims.length, 1); assert.equal(s.sent.length, 0, String(respond));
  }
});

test('host and sandbox agree on the single-line text boundary, Unicode and calibration tokens', async () => {
  for (const [valid, values] of [[true, ['好', '朋友 👋', '😀'.repeat(150), 'a'.repeat(300)]],
    [false, [null, 123, '', '  ', '\u200b', 'a'.repeat(301), '😀'.repeat(151), '\ud800', 'a\nb', 'a\tb',
      'a\u0000', 'a\u0085', 'a\u202e', 'a\u2066', 'a\u2028b', cue, '引用：' + cue, '龙魂测试-abcdef123456 你好']]]) {
    for (const text of values) {
      assert.equal(validAutoText(text), valid);
      const s = sandbox({ respond: job => ({ ...job, text }) });
      await s.handle({}, randomUUID());
      assert.equal(s.sent.length, valid ? 1 : 0, JSON.stringify(text));
    }
  }
});

test('renderer cancellation disarms a late claim before invocation or while the private handoff is pending', async () => {
  for (const when of ['before', 'during']) {
    let resolve, payload;
    const s = sandbox({ respond: job => new Promise(done => { payload = job; resolve = done; }) });
    const nonce = randomUUID();
    if (when === 'before') s.cancel({ senderId: 0 }, nonce);
    const attempt = s.handle({ senderId: 0 }, nonce);
    if (when === 'during') { s.cancel({ senderId: 0 }, nonce); resolve(payload); }
    await attempt; await s.handle({ senderId: 0 }, nonce);
    assert.equal(s.claims.length, when === 'before' ? 0 : 1);
    assert.equal(s.sent.length, 0);
  }
});
