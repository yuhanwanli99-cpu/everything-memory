import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { builtinPersonasForSettings, WHALE_PERSONA_ID, WHALE_SOURCE_SHA256 } from '../src/builtin-personas.js';
import { activeRoleText, DEFAULT_ROLES, validateRoles } from '../src/profile-controls.js';

test('the built-in ships the untouched QQBridge card and required notices, and is not enabled automatically', () => {
  const bytes = readFileSync(new URL('../vendor/qq-bridge/roles/小鲸鱼.md', import.meta.url));
  assert.equal(createHash('sha256').update(bytes).digest('hex'), WHALE_SOURCE_SHA256);
  const license = readFileSync(new URL('../vendor/qq-bridge/LICENSE', import.meta.url), 'utf8');
  assert.match(license, /PolyForm Noncommercial License 1\.0\.0/);
  assert.match(license, /Required Notice: Copyright 2026 Derpyu520 and qq-bridge contributors/);
  assert.equal(DEFAULT_ROLES.active, null);
  assert.deepEqual(DEFAULT_ROLES.roles, []);
  assert.equal(builtinPersonasForSettings()[0].content, bytes.toString('utf8'));
  assert.match(bytes.toString('utf8'), /mcp__web-search-safe__web_search/);
  assert.equal(activeRoleText(DEFAULT_ROLES), '');
});

test('built-in selection injects the projected character style without old tools, and cannot collide with any personal name', () => {
  const custom = [{ name: '小鲸鱼', content: '用户自己的小鲸鱼设定' }];
  const profile = validateRoles({ ...DEFAULT_ROLES, active: WHALE_PERSONA_ID, roles: custom });
  assert.deepEqual(profile.roles, custom);
  assert.match(activeRoleText(profile), /蓝色大肥鱼/);
  assert.match(activeRoleText(profile), /不要冒充 DeepSeek 官方/);
  assert.match(activeRoleText(profile), /群聊热闹时/);
  assert.doesNotMatch(activeRoleText(profile), /mcp__web-search-safe__|再等 5~10 分钟|用户自己的小鲸鱼设定/);
  assert.equal(activeRoleText(validateRoles({ ...profile, active: '小鲸鱼' })), custom[0].content);
  assert.equal(activeRoleText(validateRoles({ ...profile, maxInjectChars: 1000 })).length, 1000);
  assert.throws(() => validateRoles({ ...profile, active: 'builtin:unknown' }), { code: 'ROLE_INVALID' });
  assert.throws(() => validateRoles({ ...profile, roles: [{ name: WHALE_PERSONA_ID, content: 'replacement' }] }), { code: 'ROLE_INVALID' });
});

test('the whale confines its no-summary style to small talk, preserving source bytes and prompt limits', () => {
  const [card] = builtinPersonasForSettings();
  assert.equal(createHash('sha256').update(card.content, 'utf8').digest('hex'),
    '4ed5d4990a51d061682a88eb4aee7325eb3ff90930dd18030488efab7bb0e066');
  assert.match(card.content, /^3\. 不要总结、不要升华/m);
  assert.ok(Object.isFrozen(card));
  const profile = validateRoles({ ...DEFAULT_ROLES, active: WHALE_PERSONA_ID });
  const prompt = activeRoleText(profile);
  assert.doesNotMatch(prompt, /^3\. 不要总结/m);
  assert.match(prompt, /^3\. 闲聊时别刻意总结.*看摘要时就简短说清重点.*网页检索和输出格式以本轮宿主要求为准。$/m);
  assert.equal(prompt.length, card.injectChars);
  assert.ok(prompt.length <= profile.maxInjectChars);
  const short = activeRoleText(validateRoles({ ...profile, maxInjectChars: 1000 }));
  assert.equal(short, prompt.slice(0, 1000));
  assert.match(short, /网页检索和输出格式以本轮宿主要求为准/);
});
