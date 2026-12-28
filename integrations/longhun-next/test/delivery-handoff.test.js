import test from 'node:test';
import assert from 'node:assert/strict';
import { copyDraftHandoff, previewDraftHandoff } from '../src/delivery-handoff.js';

const groupId = '9900009901';
const scopeToken = '2b7bb2c11a5c324d940edebf62ab865a';
const draft = Object.freeze({ phase: 'draft_ready', groupId, draft: '小鲸鱼报告。\r\n再来一行。' });
const plan = Object.freeze({ phase: 'preview_ready', groupId, previewParts: Object.freeze([
  Object.freeze({ text: '第一条', delayMs: 0 }), Object.freeze({ text: '第二条\n带子行', delayMs: 500 })
]) });

test('only completed drafts preview; burst order is preserved while delivery metadata stays separate', () => {
  const single = previewDraftHandoff(draft, scopeToken);
  assert.equal(single.groupId, groupId);
  assert.equal(single.partCount, 1);
  assert.equal(single.text, '小鲸鱼报告。\n再来一行。');
  assert.match(single.approvalId, /^[a-f0-9]{64}$/);
  assert.equal(Object.isFrozen(single), true);
  assert.deepEqual(previewDraftHandoff(draft, scopeToken), single);
  const many = previewDraftHandoff(plan, scopeToken);
  assert.equal(many.partCount, 2);
  assert.equal(many.text, '第一条\n第二条\n带子行');
  assert.notEqual(many.approvalId, single.approvalId);
  for (const unavailable of [null, { ...draft, phase: 'captured' }, { ...draft, phase: 'drafting' }, { ...draft, phase: 'ignored' }, { ...draft, groupId: 9900009901 }]) {
    assert.equal(previewDraftHandoff(unavailable, scopeToken), null);
  }
  assert.equal(previewDraftHandoff(draft, ''), null);
});

test('copy explicitly confirms the exact preview and never reads clipboard or reports native send', () => {
  const preview = previewDraftHandoff(plan, scopeToken), writes = [];
  const clipboard = { writeText(text) { assert.equal(this, clipboard); writes.push(text); }, readText() { assert.fail('must not read clipboard'); } };
  const input = { clipboard, workbench: plan, scopeToken, approvalId: preview.approvalId };
  assert.throws(() => copyDraftHandoff({ ...input, confirm: 'true' }), { code: 'DELIVERY_CONFIRM_REQUIRED' });
  assert.deepEqual(writes, []);
  const result = copyDraftHandoff({ ...input, confirm: true });
  assert.deepEqual(writes, [preview.text]);
  assert.deepEqual(result, { copied: true, sent: false, nativeSend: false, groupId, partCount: 2, charCount: preview.text.length });
  assert.equal(Object.isFrozen(result), true);
  assert.equal(Object.hasOwn(result, 'text'), false);
});

test('new draft token, destination or text invalidates stale approval without invoking clipboard', () => {
  const clipboard = { writeText() { assert.fail('must not write clipboard'); } };
  const approvalId = previewDraftHandoff(draft, scopeToken).approvalId;
  const approved = { clipboard, workbench: draft, scopeToken, approvalId, confirm: true };
  for (const fields of [{ scopeToken: 'e3e8639f13c7378bbd40c44e2fb32ab7' }, { workbench: { ...draft, groupId: '123456' } },
    { workbench: { ...draft, draft: '已经变了' } }, { approvalId: 'stale' }]) {
    assert.throws(() => copyDraftHandoff({ ...approved, ...fields }), { code: 'DELIVERY_PREVIEW_CHANGED' });
  }
  assert.throws(() => copyDraftHandoff({ ...approved, workbench: { phase: 'idle' } }), { code: 'DELIVERY_NOT_READY' });
});

test('malformed text, controls, sparse bursts and accessor text do not produce a usable clipboard preview', () => {
  for (const text of ['\0伪造', '左\u202e右', '遗失代理\ud800', '裸\r返回', '  \n ', '简'.repeat(1601)]) {
    assert.equal(previewDraftHandoff({ ...draft, draft: text }, scopeToken), null);
  }
  const accessor = { get text() { assert.fail('must not invoke getters'); } };
  assert.equal(previewDraftHandoff({ ...plan, previewParts: [accessor] }, scopeToken), null);
  assert.equal(previewDraftHandoff({ ...plan, previewParts: Array(2) }, scopeToken), null);
  assert.equal(previewDraftHandoff({ ...plan, previewParts: Array(5).fill({ text: '多'.repeat(1200) }) }, scopeToken), null);
  assert.equal(previewDraftHandoff({ ...plan, draft: '有冲突' }, scopeToken), null);
});

test('clipboard unavailability and native errors are fixed codes and do not expose arbitrary exception contents', () => {
  const approved = { workbench: draft, scopeToken, confirm: true, approvalId: previewDraftHandoff(draft, scopeToken).approvalId };
  assert.throws(() => copyDraftHandoff(approved), { code: 'DELIVERY_CLIPBOARD_UNAVAILABLE' });
  const clipboard = { writeText() { throw Error('隐私字段'); } };
  assert.throws(() => copyDraftHandoff({ ...approved, clipboard }), { code: 'DELIVERY_CLIPBOARD_FAILED', message: 'DELIVERY_CLIPBOARD_FAILED' });
});
