import test from 'node:test';
import assert from 'node:assert/strict';
import { createV2Budget, readV2Decision, V2_DEFAULT, v2Brief, validateV2Policy } from '../src/social-v2.js';

test('V2 policy accepts only bounded, explicit settings', () => {
  const valid = { unaddressed: 'listen', minIntervalSeconds: 300, maxDraftsPerMinute: 12, draftMaxChars: 300 };
  assert.deepEqual(validateV2Policy(valid), valid);
  for (const overrides of [{ draftMaxChars: 39 }, { minIntervalSeconds: '8' }, { maxDraftsPerMinute: 13 },
    { maxDraftsPerMinute: 0 }, { minIntervalSeconds: -1 }, { unaddressed: 'chat' }, { enabled: false }]) {
    assert.throws(() => validateV2Policy({ ...V2_DEFAULT, ...overrides }), { code: 'V2_POLICY_INVALID' });
  }
  assert.throws(() => validateV2Policy({ ...V2_DEFAULT, get unaddressed() { throw Error('must not access'); } }), { code: 'V2_POLICY_INVALID' });
});

test('V2 reserves per sender cooldown and a rolling per-account decision budget', () => {
  const policy = { ...V2_DEFAULT, maxDraftsPerMinute: 2 };
  let ms = 0;
  const v2 = createV2Budget(() => ms), another = createV2Budget(() => ms);
  v2.reserve('A', policy);
  assert.throws(() => v2.reserve('A', policy), { code: 'V2_ACTOR_COOLDOWN' });
  v2.reserve('B', policy);
  another.reserve('A', policy);
  ms = 8000;
  assert.throws(() => v2.reserve('A', policy), { code: 'V2_DRAFT_BUDGET' });
  ms = 59999;
  assert.throws(() => v2.reserve('C', policy), { code: 'V2_DRAFT_BUDGET' });
  ms = 60000;
  v2.reserve('A', policy);
  v2.reset();
  v2.reserve('A', policy);
});

test('V2 decisions accept bounded drafts or abstention, never execution or explicit-call abstention', () => {
  assert.deepEqual(readV2Decision('{"action":"reply","text":" 好的 "}', V2_DEFAULT, true), { action: 'reply', text: '好的' });
  assert.deepEqual(readV2Decision('{"action":"ignore"}', V2_DEFAULT, false), { action: 'ignore' });
  assert.match(v2Brief(V2_DEFAULT, false), /不适合就旁听/);
  assert.doesNotMatch(v2Brief(V2_DEFAULT, true), /"ignore"/);
  assert.throws(() => readV2Decision('{"action":"ignore"}', V2_DEFAULT, true), { code: 'V2_DECISION_INVALID' });
  for (const raw of ['', 'null', '[]', '{"action":"send"}', '{"action":"ignore","text":"hi"}',
    '{"action":"reply","text":" "}', JSON.stringify({ action: 'reply', text: '好'.repeat(181) })]) {
    assert.throws(() => readV2Decision(raw, V2_DEFAULT, false), { code: 'V2_DECISION_INVALID' });
  }
});

test('ordinary replies are text-first in every chat prompt and keep optional legacy replies and explicit abstention', () => {
  for (const directed of [true, false]) {
    for (const automatic of [false, true]) for (const diagnostic of [false, true]) {
      const prompt = v2Brief(V2_DEFAULT, directed, true, automatic, diagnostic);
      assert.doesNotMatch(prompt, /JSON|"action"|"text"/);
      assert.match(prompt, /正文|纯文字/);
    }
    for (const text of ['收到', 'OK', '42', '👌', '3.5 版本发布了。', '好'.repeat(180)]) {
      const formats = [];
      assert.deepEqual(readV2Decision(' ' + text + ' ', V2_DEFAULT, directed, v => formats.push(v)), { action: 'reply', text });
      assert.deepEqual(formats, ['plain']);
    }
    const old = '{"text":"旧版也能用","action":"reply"}';
    for (const content of [old, '```json\n' + old + '\n```']) {
      assert.deepEqual(readV2Decision(content, V2_DEFAULT, directed), { action: 'reply', text: '旧版也能用' });
    }
  }
  assert.deepEqual(readV2Decision('【旁听】', V2_DEFAULT, false), { action: 'ignore' });
});

test('plain fallback cannot convert ambiguous control payloads or over-limit text into replies', () => {
  for (const answer of [null, ' ', '【旁听】', '【预览】', 'ignore', 'null', '[]', '{"action":"preview"}', '{"action":"ignore"}',
    '好'.repeat(181), '{"action":"reply","text":"好","text":"坏"}', '正文 {"action":"send"}', '```json\n普通文字\n```',
    '工具调用：web_search', '<think>这是内部信息</think>答复', '隐藏的to\u200bol: run', 'action: reply', 'qq_send_group_message',
    '{"action":"reply","text":"正文","groupId":"123456"}', '{"action":"reply","text":"未完成']) {
    assert.throws(() => readV2Decision(answer, V2_DEFAULT, true), { code: 'V2_DECISION_INVALID' });
  }
});
