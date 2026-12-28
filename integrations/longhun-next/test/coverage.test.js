import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { EXPECTED_TOTAL, inspectCoverageFromWorkspace, verifyCoverage } from '../scripts/verify-coverage.mjs';

const baseline = await readFile(new URL('../docs/coverage-baseline.md', import.meta.url), 'utf8');
const matrix = await readFile(new URL('../docs/feature-status.md', import.meta.url), 'utf8');

test('the 41-item ledger agrees with the fixed, unmodified denominator', () => {
  const result = inspectCoverageFromWorkspace();
  assert.deepEqual(result.errors, []);
  assert.equal(result.total, EXPECTED_TOTAL);
  assert.equal(result.listed, EXPECTED_TOTAL);
  assert.equal(result.valid, true);
  assert.equal(result.counts.不引入, 1);
});

test('the ledger catches omissions, duplicates, out-of-baseline tools and ambiguous statuses', () => {
  const changed = matrix
    .replace(/^\| `qq_send_group_message` \|[^\n]*\n/m, '')
    .replace(/\| `qq_send_private_message` \|[^|]+\|/, '| `qq_send_poke` | 未接 |')
    .replace(/\| `qq_set_wake_config` \|[^|]+\|/, '| `qq_fixture` | 口头确认 |');
  const result = verifyCoverage(baseline, changed);
  assert.equal(result.valid, false);
  assert.match(result.errors.join('\n'), /缺少功能行 qq_send_group_message/);
  assert.match(result.errors.join('\n'), /重复 qq_send_poke/);
  assert.match(result.errors.join('\n'), /不是固定基线项 qq_fixture/);
  assert.match(result.errors.join('\n'), /无效状态 口头确认/);
});

test('a newly claimed live result needs a readable evidence link, never only a renamed status', () => {
  const updated = matrix.replace(/^\| `qq_send_poke` \|[^\n]*/m,
    '| `qq_send_poke` | 新版实机通过 | 假业务 | [可读报告](reports/poke.md) |');
  const rejected = verifyCoverage(baseline, updated);
  assert.equal(rejected.valid, false);
  assert.match(rejected.errors.join('\n'), /缺少工作区中可读取的实机报告/);
  const validated = verifyCoverage(baseline, updated, { evidenceExists: ref => ref === 'reports/poke.md' });
  assert.equal(validated.valid, true);
  assert.equal(validated.verifiedNewRuntime, 1);
});
