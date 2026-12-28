import test from 'node:test';
import assert from 'node:assert/strict';
import { createManualSendProof } from '../src/manual-send-verifier.js';

const robotUid = 'u_testrobot1234', groupId = '9900009901', startedAt = 1500;
const text = '第一句\n第二句';
const frame = Object.freeze({ senderUid: robotUid, groupId, text, eventId: '1718282828212', timestampMs: 2000 });
function harness(extra) {
  let clock = startedAt;
  const proof = createManualSendProof({ robotUid, groupId, text, startedAt, now: () => clock, ...extra });
  return { proof, at: ms => { clock = ms; } };
}

test('copy starts only an expectation; exactly one new same-account and group text echo matches', () => {
  const { proof, at } = harness();
  assert.deepEqual(proof.status(), { status: 'awaiting', matched: false, expiresAt: 46500, nativeSend: false });
  at(2150);
  assert.equal(proof.observe({ ...frame, text: '第一句\r\n第二句' }), true);
  assert.equal(proof.observe(frame), false);
  assert.deepEqual(proof.status(), { status: 'matched', matched: true, expiresAt: 46500, observedAt: 2150, nativeSend: false });
  assert.equal(JSON.stringify(proof.status()).includes(frame.eventId), false);
  assert.equal(JSON.stringify(proof.status()).includes('第一句'), false);
});

test('other accounts, groups, old, future, duplicate or noncanonical events never obtain a receipt', () => {
  const { proof, at } = harness({ seenEventIds: ['88888888'] });
  at(2100);
  for (const changes of [{ senderUid: 'u_testanother' }, { groupId: '123456' }, { eventId: '88888888' }, { eventId: 129 },
    { timestampMs: 1000 }, { timestampMs: 9999999999 }, { timestampMs: '2000' }, { timestampMs: 46200 }]) {
    assert.equal(proof.observe({ ...frame, ...changes }), false);
  }
  assert.equal(proof.status().status, 'awaiting');
  assert.equal(proof.observe(frame), true);
});

test('split or partial messages are not receipts and contradictory replay of the same ID is ignored', () => {
  const { proof, at } = harness();
  at(2500);
  assert.equal(proof.observe({ ...frame, text: '第一句' }), false);
  assert.equal(proof.observe({ ...frame, eventId: '12345', text: '第二句' }), false);
  assert.equal(proof.observe(frame), false);
  assert.equal(proof.observe({ ...frame, eventId: '12346', text: '第一句\n第二句 ' }), false);
  assert.equal(proof.observe({ ...frame, eventId: '12347' }), true);
});

test('expiry and cancellation discard pending proof rather than confirming late messages', () => {
  const soon = harness({ timeoutMs: 650 });
  soon.at(2150);
  assert.equal(soon.proof.observe(frame), false);
  assert.equal(soon.proof.status().status, 'expired');
  const cancelled = harness();
  cancelled.proof.cancel();
  cancelled.at(2500);
  assert.equal(cancelled.proof.observe(frame), false);
  assert.equal(cancelled.proof.status().status, 'cancelled');
});

test('verifier rejects malformed expectations and never invokes event property accessors', () => {
  assert.throws(() => createManualSendProof({ robotUid, groupId, text: '\x00', startedAt }), { code: 'DELIVERY_PROOF_CONFIG_INVALID' });
  assert.throws(() => harness({ timeoutMs: 61000 }), { code: 'DELIVERY_PROOF_CONFIG_INVALID' });
  const { proof, at } = harness(), hostile = { ...frame, get text() { assert.fail('must not invoke getters'); } };
  at(2500);
  assert.equal(proof.observe(hostile), false);
  assert.equal(proof.status().status, 'awaiting');
});
